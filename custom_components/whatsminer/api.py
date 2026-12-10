"""Private HTTP session and authentication for one miner."""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import aiohttp

from .metrics import MinerData, parse_metrics, parse_profiles


DEFAULT_AUTH = {
    "auth_mode": "form",
    "login_path": "/admin/login",
    "username_field": "username",
    "password_field": "password",
    "token_field": "",
}

COMMANDS = {
    "stop": ("POST", "/api/suspend"),
    "start": ("POST", "/api/resume"),
    "reboot": ("POST", "/api/reboot"),
    "clear_errors": ("DELETE", "/api/clear_errors"),
}


class MinerApiError(Exception):
    """Device is unreachable or returned an unexpected response."""


class AuthenticationError(MinerApiError):
    """Credentials/session were rejected."""


def normalize_host(host: str) -> str:
    value = host.strip().rstrip("/")
    if "://" not in value:
        value = f"http://{value}"
    parsed = urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path):
        raise ValueError("Enter only an HTTP(S) host and optional port")
    try:
        parsed.port
    except ValueError as err:
        raise ValueError("Invalid port") from err
    return value


def validate_auth(config: dict) -> None:
    if config.get("auth_mode", "basic") == "basic":
        return
    if config["auth_mode"] not in ("json", "form"):
        raise ValueError("Unsupported authentication mode")
    path = config.get("login_path", "")
    parsed = urlsplit(path)
    if not path.startswith("/") or path.startswith("//") or parsed.netloc or parsed.scheme or parsed.fragment:
        raise ValueError("Login path must be a local path beginning with /")
    if not config.get("username_field") or not config.get("password_field"):
        raise ValueError("Login field names are required")


class MinerApi:
    def __init__(self, config: dict) -> None:
        config = DEFAULT_AUTH | config
        self.base_url = normalize_host(config["host"])
        self.host = urlsplit(self.base_url).netloc
        validate_auth(config)
        self.config = config
        self._session: aiohttp.ClientSession | None = None
        self._authenticated = False
        self._token: str | None = None
        self._lock = asyncio.Lock()

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            basic = None
            if self.config.get("auth_mode", "basic") == "basic":
                basic = aiohttp.BasicAuth(self.config["username"], self.config["password"])
            # Embedded devices use IP addresses. Never share cookies across miners.
            self._session = aiohttp.ClientSession(
                auth=basic, cookie_jar=aiohttp.CookieJar(unsafe=True),
                timeout=aiohttp.ClientTimeout(total=10),
            )
        return self._session

    async def async_close(self) -> None:
        if self._session is not None:
            await self._session.close()
        self._authenticated = False
        self._token = None

    async def _login(self) -> None:
        if self.config.get("auth_mode", "basic") == "basic":
            self._authenticated = True
            return
        session = self._get_session()
        session.cookie_jar.clear()
        self._token = None
        payload = {
            self.config["username_field"]: self.config["username"],
            self.config["password_field"]: self.config["password"],
        }
        if self.config["auth_mode"] == "json":
            kwargs = {"json": payload}
        else:
            # Match browser FormData: a dict would be sent as urlencoded data,
            # which this firmware does not accept as a login form.
            form = aiohttp.MultipartWriter("form-data")
            for name, value in payload.items():
                part = form.append(value)
                part.set_content_disposition("form-data", name=name)
                part.headers.pop(aiohttp.hdrs.CONTENT_TYPE, None)
            kwargs = {"data": form}
        async with session.post(self.base_url + self.config["login_path"],
                                allow_redirects=False, **kwargs) as response:
            if response.status in (401, 403):
                raise AuthenticationError("Login rejected")
            # Do not follow redirects: the cookie is enough to query the API.
            if response.status in (302, 303) and session.cookie_jar:
                if self.config.get("token_field"):
                    raise AuthenticationError("Expected a JSON login token")
            elif response.status != 200 and response.status != 204:
                raise MinerApiError("Unexpected login response")
            elif token_field := self.config.get("token_field"):
                try:
                    token = await response.json(content_type=None)
                    for part in token_field.split("."):
                        token = token[part]
                except (ValueError, KeyError, TypeError) as err:
                    raise AuthenticationError("Login token is missing") from err
                if not isinstance(token, str) or not token:
                    raise AuthenticationError("Login token is empty")
                self._token = token
            elif not session.cookie_jar:
                raise AuthenticationError("Login did not create a session cookie")
        self._authenticated = True

    async def _get(self, path: str, *, optional: bool = False) -> dict | None:
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        async with self._get_session().get(self.base_url + path, headers=headers,
                                           allow_redirects=False) as response:
            if response.status in (401, 403, 302, 303, 307, 308):
                raise AuthenticationError("Session expired or credentials rejected")
            if response.status != 200:
                if optional:
                    return None
                raise MinerApiError("Unexpected metrics response")
            if response.content_type == "text/html":
                if optional:
                    return None  # Unsupported routes may serve the firmware SPA.
                raise AuthenticationError("API returned a login page")
            try:
                data = await response.json(content_type=None)
            except ValueError as err:
                if optional:
                    return None
                raise MinerApiError("Metrics response is not JSON") from err
            if not isinstance(data, dict):
                if optional:
                    return None
                raise MinerApiError("Metrics response is not an object")
            return data

    async def _send_command(self, command: str) -> None:
        method, path = COMMANDS[command]
        await self._send_mutation(method, path, {} if command == "reboot" else None)

    async def _send_mutation(self, method: str, path: str, payload: dict | None,
                             *, require_success: bool = False) -> None:
        headers = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        kwargs = {"json": payload} if payload is not None else {}
        async with self._get_session().request(
            method, self.base_url + path, headers=headers,
            allow_redirects=False, **kwargs,
        ) as response:
            if response.status in (401, 403):
                raise AuthenticationError("Command authentication rejected")
            if not 200 <= response.status < 300:
                raise MinerApiError("Miner command was not confirmed")
            body = await response.read()
            if response.content_type == "text/html" or body.lstrip().startswith(b"<"):
                raise MinerApiError("Unexpected command response; result is unknown")
            result = None
            if body and response.content_type == "application/json":
                try:
                    result = await response.json()
                except ValueError as err:
                    raise MinerApiError("Invalid command response; result is unknown") from err
                if result is False or (isinstance(result, dict) and (
                    result.get("success") is False or result.get("success") == 0
                    or result.get("error_on") is True or bool(result.get("error"))
                    or result.get("status") in ("error", "failed", "failure")
                )):
                    raise MinerApiError("Miner rejected the command")
            if require_success and not (isinstance(result, dict) and result.get("success") is True):
                raise MinerApiError("Profile selection was not confirmed")

    async def async_apply_profile(self, power: int, profile_type: int = 0) -> None:
        if type(profile_type) is not int or profile_type not in (0, 1):
            raise MinerApiError("Unsupported profile type")
        if type(power) is not int or power <= 0:
            raise MinerApiError("Invalid profile power")
        async with self._lock:
            try:
                for attempt in range(2):
                    if not self._authenticated:
                        await self._login()
                    try:
                        profiles = parse_profiles(await self._get("/api/profiles"))
                        offered = {profile.power for profile in profiles or ()
                                   if profile_type == 0 or (profile.rate is not None and profile.rate > 0)}
                        if power not in offered:
                            raise MinerApiError("Profile is not offered by this miner")
                        await self._send_mutation("POST", "/api/tune/v4/apply", {
                            "profile": power, "ut_speed": 0, "profile_type": profile_type,
                        }, require_success=True)
                        return
                    except AuthenticationError:
                        self._authenticated = False
                        if attempt or self.config["auth_mode"] == "basic":
                            raise
            except (aiohttp.ClientError, TimeoutError) as err:
                raise MinerApiError("No profile confirmation; result is unknown") from err

    async def _optional_data(self, path: str) -> dict | None:
        try:
            return await self._get(path, optional=True)
        except (aiohttp.ClientError, TimeoutError):
            return None

    async def async_command(self, command: str) -> None:
        """Send one explicit action, serialized with polling for this miner."""
        if command not in COMMANDS:
            raise MinerApiError("Unsupported miner command")
        async with self._lock:
            try:
                for attempt in range(2):
                    if not self._authenticated:
                        await self._login()
                    try:
                        await self._send_command(command)
                        return
                    except AuthenticationError:
                        self._authenticated = False
                        # Only an explicit auth rejection permits a retry.
                        # Never replay a mutation on timeout, disconnect or redirect.
                        if attempt or self.config["auth_mode"] == "basic":
                            raise
            except (aiohttp.ClientError, TimeoutError) as err:
                raise MinerApiError("No command confirmation; result is unknown") from err

    async def async_get_data(self) -> MinerData:
        async with self._lock:
            try:
                for attempt in range(2):
                    if not self._authenticated:
                        await self._login()
                    try:
                        # Sequential requests also work with single-worker firmware.
                        info = await self._get("/api/info_app")
                        temperatures = await self._get("/api/get_chip_temps")
                        errors = await self._optional_data("/api/error_code")
                        profiles = await self._optional_data("/api/profiles")
                        profile_state = await self._optional_data("/api/profile_v0")
                        return parse_metrics(info, temperatures, errors, profiles, profile_state)
                    except AuthenticationError:
                        self._authenticated = False
                        if attempt or self.config.get("auth_mode", "basic") == "basic":
                            raise
            except (aiohttp.ClientError, TimeoutError) as err:
                raise MinerApiError("Miner HTTP request failed") from err
        raise MinerApiError("Could not read miner metrics")
