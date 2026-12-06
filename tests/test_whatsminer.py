"""Run with python -m unittest discover -s tests -v (aiohttp required)."""
import base64
import importlib
from pathlib import Path
import sys
import types
import unittest

from aiohttp import web

# Import the standalone adapter without executing the HA integration's __init__.
PACKAGE = "whatsminer_under_test"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "whatsminer")]
sys.modules[PACKAGE] = package
api_module = importlib.import_module(f"{PACKAGE}.api")
metrics = importlib.import_module(f"{PACKAGE}.metrics")

INFO = {
    "miner_status": "running", "real_hash_rate": 223.68, "power": 4456,
    "rate_unit": "TH/s", "miner_type": "M61_VL50",
    "network_info": {"macaddr": "02:00:00:00:00:01"},
}
# Compact representative rows with extrema from the supplied device response.
TEMPS = {"values": [[70, 75, 82], [76, 96, 74], [74, 86, 71]]}


class MetricsTest(unittest.TestCase):
    def test_device_metrics_and_board_extrema(self):
        data = metrics.parse_metrics(INFO, TEMPS)
        self.assertEqual(data.hashrate, 223.68)
        self.assertEqual(data.rate_unit, "TH/s")
        self.assertEqual(data.power, 4456)
        self.assertEqual([(t.minimum, t.maximum) for t in data.boards.values()],
                         [(70, 82), (74, 96), (71, 86)])

    def test_missing_invalid_and_zero_readings(self):
        data = metrics.parse_metrics({"miner_status": "stopped", "power": 0},
                                     {"values": [[], [None, "nan", True], [0, "12.5", "bad"]]})
        self.assertEqual(data.power, 0)
        self.assertIsNone(data.hashrate)
        self.assertIsNone(data.boards[0].minimum)
        self.assertIsNone(data.boards[1].maximum)
        self.assertEqual(data.boards[2].minimum, 0)
        self.assertEqual(data.boards[2].maximum, 12.5)

    def test_reject_login_page_json_and_bad_temperature_structure(self):
        for info, temps in [({}, TEMPS), (INFO, {}), (INFO, {"values": [2]})]:
            with self.assertRaises(ValueError):
                metrics.parse_metrics(info, temps)

    def test_host_and_local_login_path_validation(self):
        self.assertEqual(api_module.normalize_host("192.168.1.108"), "http://192.168.1.108")
        for host in ("http://user:pass@device", "ftp://device", "http://device/docs", "http://device:bad"):
            with self.assertRaises(ValueError):
                api_module.normalize_host(host)
        for path in ("https://other/login", "//other/login", "login"):
            with self.assertRaises(ValueError):
                api_module.validate_auth({"auth_mode": "json", "login_path": path})

    def test_invalid_optional_metadata_is_not_exposed(self):
        info = INFO | {"rate_unit": [], "miner_type": {}, "version": 123,
                       "network_info": {"macaddr": True}}
        data = metrics.parse_metrics(info, TEMPS)
        self.assertIsNone(data.rate_unit)
        self.assertIsNone(data.model)
        self.assertIsNone(data.version)
        self.assertIsNone(data.mac)

    def test_metadata_whitespace_is_trimmed(self):
        data = metrics.parse_metrics(INFO | {"rate_unit": " TH/s "}, TEMPS)
        self.assertEqual(data.rate_unit, "TH/s")

    def test_average_board_extrema_have_equal_weight(self):
        data = metrics.parse_metrics(INFO, {"values": [[10, 20], [30, 40, 50, 60], [50, 70]]})
        self.assertEqual(data.average_minimum_temperature, 30)
        self.assertEqual(data.average_maximum_temperature, 50)

    def test_average_extrema_skip_invalid_boards_and_preserve_zero(self):
        data = metrics.parse_metrics(INFO, {"values": [[], [None, True, "nan"], [0, 10], [20, 30]]})
        self.assertEqual(data.average_minimum_temperature, 10)
        self.assertEqual(data.average_maximum_temperature, 20)

    def test_average_extrema_unavailable_without_valid_temperatures(self):
        for rows in ([], [[], [None, "inf", "bad"]]):
            data = metrics.parse_metrics(INFO, {"values": rows})
            self.assertIsNone(data.average_minimum_temperature)
            self.assertIsNone(data.average_maximum_temperature)


class ApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.logins = 0
        self.expire = False
        self.bad_password = False
        self.login_redirect = False
        self.expire_html = False
        self.login_content_type = None
        self.login_message_only = False
        self.expected_credentials = {"username": "test-user", "password": "test-pass"}
        self.mode = "cookie"
        self.temperatures_payload = TEMPS
        self.metrics_status = 200
        self.requests = []
        self.clients = []
        app = web.Application()
        app.router.add_post("/example-login", self.login)
        app.router.add_post("/admin/login", self.login)
        app.router.add_get("/api/info_app", self.read_info)
        app.router.add_get("/api/get_chip_temps", self.read_temperatures)
        # The real firmware serves its SPA at unprefixed routes, with HTTP 200.
        app.router.add_get("/info_app", self.spa_page)
        app.router.add_get("/get_chip_temps", self.spa_page)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.host = f"http://127.0.0.1:{port}"

    async def asyncTearDown(self):
        for client in self.clients:
            await client.async_close()
        await self.runner.cleanup()

    def client(self, **overrides):
        config = {"host": self.host, "username": "test-user", "password": "test-pass",
                  "auth_mode": "json", "login_path": "/example-login",
                  "username_field": "username", "password_field": "password"}
        config.update(overrides)
        client = api_module.MinerApi(config)
        self.clients.append(client)
        return client

    async def login(self, request):
        self.logins += 1
        self.login_content_type = request.content_type
        if request.path == "/admin/login" and request.content_type != "multipart/form-data":
            raise web.HTTPUnauthorized()
        payload = await request.json() if request.content_type == "application/json" else await request.post()
        if self.bad_password or payload != self.expected_credentials:
            raise web.HTTPUnauthorized()
        response = (web.Response(status=303, headers={"Location": "/admin/"})
                    if self.login_redirect else
                    web.json_response({"message": "ok"} if self.login_message_only else
                                      {"session": {"token": f"token-{self.logins}"}}))
        if self.mode == "cookie":
            response.set_cookie("session", str(self.logins))
        return response

    async def spa_page(self, request):
        return web.Response(text="<html>MINER application</html>", content_type="text/html")

    def authorized(self, request):
        if self.mode == "basic":
            encoded = base64.b64encode(b"test-user:test-pass").decode()
            return request.headers.get("Authorization") == f"Basic {encoded}"
        if self.mode == "bearer":
            return request.headers.get("Authorization") == f"Bearer token-{self.logins}"
        return request.cookies.get("session") == str(self.logins) and self.logins > 0

    async def read_info(self, request):
        self.requests.append(request.path)
        if self.metrics_status != 200:
            return web.Response(status=self.metrics_status)
        if self.expire_html:
            self.expire_html = False
            return web.Response(text="<html>Login</html>", content_type="text/html")
        if not self.authorized(request):
            raise web.HTTPUnauthorized()
        return web.json_response(INFO)

    async def read_temperatures(self, request):
        self.requests.append(request.path)
        if self.expire:
            self.expire = False
            raise web.HTTPUnauthorized()
        if not self.authorized(request):
            raise web.HTTPUnauthorized()
        return web.json_response(self.temperatures_payload)

    async def test_cookie_login_reused_and_session_renewed(self):
        client = self.client()
        self.assertEqual((await client.async_get_data()).power, 4456)
        await client.async_get_data()
        self.assertEqual(self.logins, 1)
        self.expire = True
        await client.async_get_data()
        self.assertEqual(self.logins, 2)
        self.assertEqual(self.requests[-4:], ["/api/info_app", "/api/get_chip_temps", "/api/info_app", "/api/get_chip_temps"])

    async def test_nested_bearer_token(self):
        self.mode = "bearer"
        data = await self.client(token_field="session.token").async_get_data()
        self.assertEqual(data.hashrate, 223.68)

    async def test_form_cookie_login(self):
        self.assertEqual((await self.client(auth_mode="form").async_get_data()).status, "running")

    async def test_default_admin_form_login_and_redirect(self):
        self.login_redirect = True
        client = api_module.MinerApi({"host": self.host, "username": "test-user", "password": "test-pass"})
        self.clients.append(client)
        self.assertEqual((await client.async_get_data()).power, 4456)
        self.assertEqual(self.login_content_type, "multipart/form-data")
        self.assertEqual(self.logins, 1)

    async def test_real_firmware_multipart_login_and_api_prefix(self):
        self.login_message_only = True
        client = api_module.MinerApi({"host": self.host, "username": "test-user", "password": "test-pass"})
        self.clients.append(client)
        data = await client.async_get_data()
        self.assertEqual(data.hashrate, 223.68)
        self.assertEqual(len(data.boards), 3)
        self.assertEqual(self.login_content_type, "multipart/form-data")
        self.assertEqual(self.requests, ["/api/info_app", "/api/get_chip_temps"])

    async def test_multipart_credentials_preserve_special_characters(self):
        password = "test + &=\"пароль"
        self.expected_credentials["password"] = password
        data = await self.client(auth_mode="form", login_path="/admin/login",
                                 password=password).async_get_data()
        self.assertEqual(data.status, "running")

    async def test_html_login_page_renews_session(self):
        client = self.client()
        await client.async_get_data()
        self.expire_html = True
        await client.async_get_data()
        self.assertEqual(self.logins, 2)

    async def test_basic_auth(self):
        self.mode = "basic"
        await self.client(auth_mode="basic").async_get_data()
        self.assertEqual(self.logins, 0)

    async def test_bad_password_does_not_loop(self):
        self.bad_password = True
        with self.assertRaises(api_module.AuthenticationError):
            await self.client().async_get_data()
        self.assertEqual(self.logins, 1)

    async def test_missing_token_rejected(self):
        with self.assertRaises(api_module.AuthenticationError):
            await self.client(token_field="missing").async_get_data()

    async def test_sessions_are_isolated_between_entries(self):
        first, second = self.client(), self.client()
        await first.async_get_data()
        await second.async_get_data()
        self.assertIsNot(first._session.cookie_jar, second._session.cookie_jar)

    async def test_persistent_session_rejection_retries_only_once(self):
        self.metrics_status = 403
        with self.assertRaises(api_module.AuthenticationError):
            await self.client().async_get_data()
        self.assertEqual(self.logins, 2)

    async def test_server_error_does_not_trigger_reauthentication(self):
        self.metrics_status = 503
        with self.assertRaises(api_module.MinerApiError):
            await self.client().async_get_data()
        self.assertEqual(self.logins, 1)

    async def test_bad_temperature_cycle_recovers_without_new_login(self):
        client = self.client()
        self.temperatures_payload = {"values": [None]}
        with self.assertRaises(ValueError):
            await client.async_get_data()
        self.temperatures_payload = TEMPS
        self.assertEqual((await client.async_get_data()).power, 4456)
        self.assertEqual(self.logins, 1)

    async def test_closed_session_can_be_reopened(self):
        client = self.client()
        await client.async_get_data()
        session = client._session
        await client.async_close()
        self.assertTrue(session.closed)
        self.assertEqual((await client.async_get_data()).power, 4456)
        self.assertEqual(self.logins, 2)


if __name__ == "__main__":
    unittest.main()
