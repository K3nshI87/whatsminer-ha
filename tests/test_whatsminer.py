"""Run with python -m unittest discover -s tests -v (aiohttp required)."""
import asyncio
import base64
import importlib
import json
from pathlib import Path
import sys
import types
import unittest

import aiohttp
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
ERRORS = {"error-code": [{
    "269": "2026-01-02 03:04:05",
    "reason": "Power input over-current warning. code: 0x1000000000",
}]}
PROFILES = {"profiles": [{"power": 2000, "rate": 57142, "freq": 462},
                         {"power": 3450, "rate": 98592, "freq": 798}]}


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

    def test_device_error_code_reason_and_timestamp(self):
        data = metrics.parse_metrics(INFO, TEMPS, ERRORS)
        self.assertEqual(data.errors, "269: Power input over-current warning. code: 0x1000000000")
        self.assertEqual(data.error_details, (metrics.MinerError(
            "269", "Power input over-current warning. code: 0x1000000000", "2026-01-02 03:04:05"
        ),))

    def test_no_errors_is_distinct_from_unreadable_errors(self):
        self.assertEqual(metrics.parse_metrics(INFO, TEMPS, {"error-code": []}).errors, "Ошибок нет")
        for payload in (None, {}, [], {"error-code": None}, {"error-code": [None]},
                        {"error-code": [{}]}, {"error-code": [{"reason": "unknown"}]}):
            self.assertIsNone(metrics.parse_metrics(INFO, TEMPS, payload).errors)

    def test_multiple_errors_and_long_state_preserve_full_details(self):
        reason = "Warning " * 100
        data = metrics.parse_metrics(INFO, TEMPS, {"error-code": [
            {"100": "first date", "reason": reason},
            {"200": "second date", "reason": "Another warning"},
        ]})
        self.assertEqual(len(data.errors), 255)
        self.assertTrue(data.errors.endswith("..."))
        self.assertEqual(len(data.error_details), 2)
        self.assertEqual(data.error_details[0].reason, reason.strip())
        self.assertEqual(data.error_details[1].code, "200")

    def test_error_without_description_still_shows_its_code(self):
        data = metrics.parse_metrics(INFO, TEMPS, {"error-code": [{"269": None}]})
        self.assertEqual(data.errors, "269")

    def test_error_parser_keeps_only_allowed_fields(self):
        from dataclasses import asdict

        data = metrics.parse_metrics(INFO, TEMPS, {"error-code": [{
            "269": "example date", "reason": "Example warning", "token": "test-secret",
        }], "private": "ignored"})
        self.assertEqual(asdict(data.error_details[0]), {
            "code": "269", "reason": "Example warning", "timestamp": "example date",
        })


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
        self.error_status = 200
        self.error_payload = {"error-code": []}
        self.error_html = False
        self.expire_errors = False
        self.command_status = 200
        self.profiles_payload = PROFILES
        self.profiles_status = 200
        self.profile_state = {"power": "3450", "type": "0", "tune_value": "3450 W"}
        self.command_payload = {"success": True}
        self.command_reply = "json"
        self.command_delay = 0
        self.expire_command = False
        self.command_requests = []
        self.redirect_visits = 0
        self.requests = []
        self.clients = []
        app = web.Application()
        app.router.add_post("/example-login", self.login)
        app.router.add_post("/admin/login", self.login)
        app.router.add_get("/api/info_app", self.read_info)
        app.router.add_get("/api/get_chip_temps", self.read_temperatures)
        app.router.add_get("/api/error_code", self.read_errors)
        app.router.add_get("/api/profiles", self.read_profiles)
        app.router.add_get("/api/profile_v0", self.read_profile_state)
        app.router.add_post("/api/tune/v4/apply", self.command)
        for method, path in api_module.COMMANDS.values():
            app.router.add_route(method, path, self.command)
        app.router.add_get("/redirect-target", self.redirect_target)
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

    async def read_errors(self, request):
        self.requests.append(request.path)
        if self.expire_errors:
            self.expire_errors = False
            raise web.HTTPUnauthorized()
        if not self.authorized(request):
            raise web.HTTPUnauthorized()
        if self.error_html:
            return await self.spa_page(request)
        return web.json_response(self.error_payload, status=self.error_status)

    async def command(self, request):
        self.requests.append(request.path)
        self.command_requests.append((request.method, request.path, await request.read()))
        if self.expire_command:
            self.expire_command = False
            raise web.HTTPUnauthorized()
        if not self.authorized(request):
            raise web.HTTPUnauthorized()
        if self.command_delay:
            await asyncio.sleep(self.command_delay)
        if self.command_reply == "disconnect":
            request.transport.close()
            return web.Response()
        if self.command_reply == "html":
            return await self.spa_page(request)
        if self.command_reply == "redirect":
            return web.Response(status=303, headers={"Location": "/redirect-target"})
        if self.command_reply == "invalid_json":
            return web.Response(text="not json", content_type="application/json")
        if self.command_status == 204:
            return web.Response(status=204)
        return web.json_response(self.command_payload, status=self.command_status)

    async def read_profiles(self, request):
        self.requests.append(request.path)
        if not self.authorized(request):
            raise web.HTTPUnauthorized()
        return web.json_response(self.profiles_payload, status=self.profiles_status)

    async def read_profile_state(self, request):
        self.requests.append(request.path)
        if not self.authorized(request):
            raise web.HTTPUnauthorized()
        return web.json_response(self.profile_state)

    async def redirect_target(self, request):
        self.redirect_visits += 1
        return web.json_response({"success": True})

    async def test_password_reset_recovers_with_fresh_client(self):
        old = self.client(auth_mode="form", login_path="/admin/login")
        await old.async_get_data()
        self.expected_credentials = {"username": "test-user", "password": "reset-test-password"}
        self.logins += 1  # A reboot invalidates the previously issued session cookie.
        with self.assertRaises(api_module.AuthenticationError):
            await old.async_get_data()
        await old.async_close()
        self.assertTrue(old._session.closed)
        fresh = self.client(auth_mode="form", login_path="/admin/login",
                            password="reset-test-password")
        self.assertEqual((await fresh.async_get_data()).power, INFO["power"])
        self.assertEqual(self.command_requests, [])

    async def test_cookie_login_reused_and_session_renewed(self):
        client = self.client()
        self.assertEqual((await client.async_get_data()).power, 4456)
        await client.async_get_data()
        self.assertEqual(self.logins, 1)
        self.expire = True
        await client.async_get_data()
        self.assertEqual(self.logins, 2)
        self.assertEqual(self.requests[-7:], ["/api/info_app", "/api/get_chip_temps", "/api/info_app", "/api/get_chip_temps", "/api/error_code", "/api/profiles", "/api/profile_v0"])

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
        self.assertEqual(self.requests, ["/api/info_app", "/api/get_chip_temps", "/api/error_code", "/api/profiles", "/api/profile_v0"])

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

    async def test_error_appears_and_clears_on_next_poll(self):
        client = self.client()
        self.error_payload = ERRORS
        self.assertTrue((await client.async_get_data()).errors.startswith("269:"))
        self.error_payload = {"error-code": []}
        self.assertEqual((await client.async_get_data()).errors, "Ошибок нет")
        self.assertEqual(self.logins, 1)

    async def test_optional_error_endpoint_failure_preserves_metrics(self):
        client = self.client()
        for status in (404, 405, 500, 503):
            with self.subTest(status=status):
                self.error_status = status
                data = await client.async_get_data()
                self.assertEqual(data.hashrate, 223.68)
                self.assertIsNone(data.errors)
        self.assertEqual(self.logins, 1)

    async def test_unsupported_error_route_serving_html_preserves_metrics(self):
        self.error_html = True
        data = await self.client().async_get_data()
        self.assertEqual(data.power, 4456)
        self.assertIsNone(data.errors)
        self.assertEqual(self.logins, 1)

    async def test_malformed_error_response_recovers_without_reauth(self):
        client = self.client()
        for payload in ([], {"error-code": [False]}):
            self.error_payload = payload
            data = await client.async_get_data()
            self.assertEqual(data.power, 4456)
            self.assertIsNone(data.errors)
        self.error_payload = {"error-code": []}
        self.assertEqual((await client.async_get_data()).errors, "Ошибок нет")
        self.assertEqual(self.logins, 1)

    async def test_expired_session_at_errors_repeats_complete_poll_once(self):
        self.expire_errors = True
        data = await self.client().async_get_data()
        self.assertEqual(data.errors, "Ошибок нет")
        self.assertEqual(self.logins, 2)
        self.assertEqual(self.requests, ["/api/info_app", "/api/get_chip_temps", "/api/error_code"] +
                         ["/api/info_app", "/api/get_chip_temps", "/api/error_code", "/api/profiles", "/api/profile_v0"])

    async def test_error_authentication_failure_is_not_swallowed(self):
        self.error_status = 403
        with self.assertRaises(api_module.AuthenticationError):
            await self.client().async_get_data()
        self.assertEqual(self.logins, 2)

    async def test_command_routes_methods_and_bodies_match_firmware(self):
        client = self.client()
        expected = [
            ("start", "POST", "/api/resume", b""),
            ("stop", "POST", "/api/suspend", b""),
            ("reboot", "POST", "/api/reboot", b"{}"),
            ("clear_errors", "DELETE", "/api/clear_errors", b""),
        ]
        for command, method, path, body in expected:
            await client.async_command(command)
            self.assertEqual(self.command_requests[-1], (method, path, body))
        self.assertEqual(self.logins, 1)

    async def test_unknown_command_never_connects(self):
        with self.assertRaises(api_module.MinerApiError):
            await self.client().async_command("factory_reset")
        self.assertEqual(self.command_requests, [])
        self.assertEqual(self.logins, 0)

    async def test_command_expired_session_renews_once(self):
        self.expire_command = True
        await self.client().async_command("start")
        self.assertEqual(self.logins, 2)
        self.assertEqual(len(self.command_requests), 2)

    async def test_command_auth_rejection_does_not_loop(self):
        self.command_status = 403
        with self.assertRaises(api_module.AuthenticationError):
            await self.client().async_command("stop")
        self.assertEqual(self.logins, 2)
        self.assertEqual(len(self.command_requests), 2)

    async def test_command_server_error_is_not_replayed(self):
        self.command_status = 500
        with self.assertRaises(api_module.MinerApiError):
            await self.client().async_command("reboot")
        self.assertEqual(self.logins, 1)
        self.assertEqual(len(self.command_requests), 1)

    async def test_command_rejection_in_successful_http_response(self):
        client = self.client()
        for payload in ({"success": False}, {"success": 0}, {"error": "rejected"},
                        {"error_on": True}, {"status": "failed"}, False):
            with self.subTest(payload=payload):
                self.command_payload = payload
                before = len(self.command_requests)
                with self.assertRaises(api_module.MinerApiError):
                    await client.async_command("stop")
                self.assertEqual(len(self.command_requests), before + 1)

    async def test_command_unexpected_responses_are_not_replayed(self):
        client = self.client()
        for response in ("html", "redirect", "invalid_json"):
            with self.subTest(response=response):
                self.command_reply = response
                before = len(self.command_requests)
                with self.assertRaises(api_module.MinerApiError):
                    await client.async_command("reboot")
                self.assertEqual(len(self.command_requests), before + 1)
        self.assertEqual(self.redirect_visits, 0)
        self.assertEqual(self.logins, 1)

    async def test_command_disconnect_is_not_replayed(self):
        self.command_reply = "disconnect"
        with self.assertRaises(api_module.MinerApiError):
            await self.client().async_command("reboot")
        self.assertEqual(len(self.command_requests), 1)
        self.assertEqual(self.logins, 1)

    async def test_command_timeout_is_not_replayed(self):
        self.command_delay = 0.4
        client = self.client()
        client._session = aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=aiohttp.ClientTimeout(total=0.2)
        )
        with self.assertRaises(api_module.MinerApiError):
            await client.async_command("reboot")
        self.assertEqual(len(self.command_requests), 1)
        self.assertEqual(self.logins, 1)

    async def test_command_accepts_empty_success(self):
        self.command_status = 204
        await self.client().async_command("clear_errors")
        self.assertEqual(len(self.command_requests), 1)

    async def test_command_uses_existing_bearer_session(self):
        self.mode = "bearer"
        client = self.client(token_field="session.token")
        await client.async_get_data()
        await client.async_command("start")
        self.assertEqual(self.logins, 1)

    async def test_command_and_poll_do_not_interleave(self):
        client = self.client()
        await asyncio.gather(client.async_get_data(), client.async_command("stop"))
        self.assertEqual(self.requests, [
            "/api/info_app", "/api/get_chip_temps", "/api/error_code", "/api/profiles", "/api/profile_v0", "/api/suspend"
        ])
        self.assertEqual(self.logins, 1)

    async def test_profile_apply_matches_captured_request(self):
        await self.client().async_apply_profile(3450)
        method, path, body = self.command_requests[0]
        self.assertEqual((method, path), ("POST", "/api/tune/v4/apply"))
        self.assertEqual(json.loads(body), {"profile": 3450, "ut_speed": 0, "profile_type": 0})
        self.assertEqual(len(self.command_requests), 1)

    async def test_hashrate_profile_matches_capture_and_readback(self):
        self.profiles_payload = {"profiles": [{"power": 3425, "rate": 103796, "freq": 710}]}
        self.profile_state = {"power": "3425", "type": "1", "tune_value": "103796 GH/s"}
        client = self.client()
        await client.async_apply_profile(3425, profile_type=1)
        self.assertEqual(json.loads(self.command_requests[0][2]),
                         {"profile": 3425, "ut_speed": 0, "profile_type": 1})
        data = await client.async_get_data()
        self.assertEqual(data.profile_hashrate_power, 3425)
        self.assertIsNone(data.profile_power)
        self.profile_state = {"power": "3425", "type": "0"}
        data = await client.async_get_data()
        self.assertIsNone(data.profile_hashrate_power)
        self.assertEqual(data.profile_power, 3425)

    async def test_hashrate_requires_valid_rate_and_confirmed_type(self):
        client = self.client()
        for mode in (True, False, 2, -1, "1", None):
            with self.subTest(mode=mode), self.assertRaises(api_module.MinerApiError):
                await client.async_apply_profile(3450, profile_type=mode)
        for rate in (None, 0, -1, True, "nan", "inf"):
            self.profiles_payload = {"profiles": [{"power": 3450, "rate": rate}]}
            with self.subTest(rate=rate), self.assertRaises(api_module.MinerApiError):
                await client.async_apply_profile(3450, profile_type=1)
        self.assertEqual(self.command_requests, [])

    async def test_hashrate_uncertain_response_is_not_replayed(self):
        self.command_reply = "disconnect"
        with self.assertRaises(api_module.MinerApiError):
            await self.client().async_apply_profile(3450, profile_type=1)
        self.assertEqual(len(self.command_requests), 1)

    async def test_profile_not_offered_or_invalid_never_applied(self):
        client = self.client()
        for value in (True, 0, -1, "3450", 3450.5, 4000):
            with self.subTest(value=value), self.assertRaises(api_module.MinerApiError):
                await client.async_apply_profile(value)
        self.assertEqual(self.command_requests, [])

    async def test_profile_list_refreshed_before_every_apply(self):
        client = self.client()
        await client.async_get_data()
        self.profiles_payload = {"profiles": [{"power": 2000}]}
        with self.assertRaises(api_module.MinerApiError):
            await client.async_apply_profile(3450)
        self.assertEqual(self.command_requests, [])

    async def test_profile_changes_read_back_from_device(self):
        client = self.client()
        data = await client.async_get_data()
        self.assertEqual(data.profile_power, 3450)
        self.assertEqual([p.power for p in data.profiles], [2000, 3450])
        self.profile_state = {"power": "2000", "type": "0", "tune_value": "2000 W"}
        self.assertEqual((await client.async_get_data()).profile_power, 2000)

    async def test_profile_endpoint_failure_preserves_metrics(self):
        self.profiles_status = 404
        data = await self.client().async_get_data()
        self.assertEqual(data.power, 4456)
        self.assertIsNone(data.profiles)

    async def test_profile_auth_rejection_renews_once(self):
        self.expire_command = True
        await self.client().async_apply_profile(3450)
        self.assertEqual(self.logins, 2)
        self.assertEqual(len(self.command_requests), 2)

    async def test_profile_rejection_or_missing_receipt_not_replayed(self):
        client = self.client()
        for payload in ({"success": False}, {"message": "ok"}):
            self.command_payload = payload
            before = len(self.command_requests)
            with self.assertRaises(api_module.MinerApiError):
                await client.async_apply_profile(3450)
            self.assertEqual(len(self.command_requests), before + 1)

    async def test_profile_disconnect_not_replayed(self):
        self.command_reply = "disconnect"
        with self.assertRaises(api_module.MinerApiError):
            await self.client().async_apply_profile(3450)
        self.assertEqual(len(self.command_requests), 1)


class ProfileParsingTest(unittest.TestCase):
    def test_sorting_and_unsupported_shapes(self):
        self.assertEqual([p.power for p in metrics.parse_profiles({"profiles": [
            {"power": 3450}, {"power": 2000}]
        })], [2000, 3450])
        for payload in (None, {}, {"profiles": [None]}, {"profiles": [{"power": True}]},
                        {"profiles": [{"power": 2000}, {"power": 2000}]},
                        {"profiles": [{"power": -1}]}):
            self.assertIsNone(metrics.parse_profiles(payload))

    def test_current_profile_only_for_confirmed_type(self):
        self.assertEqual(metrics.parse_profile_power({"power": "3450", "type": "0"}), 3450)
        for payload in ({"power": "3450", "type": "1"}, {"power": 3450},
                        {"power": True, "type": "0"}, None):
            self.assertIsNone(metrics.parse_profile_power(payload))


if __name__ == "__main__":
    unittest.main()
