"""Credential repair on real HA flow helpers; the ASIC API is mocked."""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

HAS_HOME_ASSISTANT = importlib.util.find_spec("homeassistant") is not None
if HAS_HOME_ASSISTANT:
    from homeassistant.helpers.typing import Undefined

    from custom_components.whatsminer.api import DEFAULT_AUTH, AuthenticationError, MinerApiError
    from custom_components.whatsminer.config_flow import WhatsminerConfigFlow


@unittest.skipUnless(HAS_HOME_ASSISTANT, "Home Assistant is installed in the dedicated CI job")
class CredentialRepairTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = DEFAULT_AUTH | {
            "host": "http://192.0.2.10", "username": "test-user",
            "password": "old-test-password", "scan_interval": 45,
        }
        self.entry = SimpleNamespace(
            entry_id="existing-entry", title="Test miner", unique_id="001122334455", data=self.config.copy(),
            update_listeners=[], async_get_active_flows=Mock(return_value=[]),
        )
        self.hass = Mock()
        self.hass.config_entries.async_get_known_entry.return_value = self.entry
        self.hass.config_entries.async_entries.return_value = [self.entry]
        self.hass.config_entries.async_update_entry.return_value = True
        self.api = SimpleNamespace(
            host="192.0.2.10", async_get_data=AsyncMock(return_value=SimpleNamespace(mac=None)),
            async_close=AsyncMock(),
        )
        self.api_factory = self.enterContext(patch(
            "custom_components.whatsminer.config_flow.MinerApi", return_value=self.api,
        ))

    def flow(self, source):
        flow = WhatsminerConfigFlow()
        flow.hass = self.hass
        flow.handler = "whatsminer"
        flow.flow_id = "repair-flow"
        flow.context = {"source": source, "entry_id": self.entry.entry_id}
        return flow

    def assert_repaired(self, result, password="new-test-password"):
        self.assertEqual(result["type"], "abort")
        update = self.hass.config_entries.async_update_entry.call_args.kwargs
        self.assertIs(update["entry"], self.entry)
        self.assertEqual(update["data"]["password"], password)
        self.assertEqual(update["data"]["host"], self.config["host"])
        self.assertEqual(update["data"]["scan_interval"], 45)
        self.assertIs(update["unique_id"], Undefined)
        self.hass.config_entries.async_schedule_reload.assert_called_once_with("existing-entry")
        self.api.async_close.assert_awaited_once()

    async def test_reauth_survives_same_missing_or_changed_mac(self):
        for mac in ("00:11:22:33:44:55", None, "00:11:22:33:44:66"):
            with self.subTest(mac=mac):
                self.hass.config_entries.async_update_entry.reset_mock()
                self.hass.config_entries.async_schedule_reload.reset_mock()
                self.api.async_close.reset_mock()
                self.api.async_get_data.return_value = SimpleNamespace(mac=mac)
                flow = self.flow("reauth")
                form = await flow.async_step_reauth(self.config)
                self.assertEqual(form["step_id"], "reauth_confirm")
                result = await flow.async_step_reauth_confirm({
                    "username": "test-user", "password": "new-test-password",
                })
                self.assertEqual(result["reason"], "reauth_successful")
                self.assert_repaired(result)

    async def test_manual_reconfigure_validates_and_reloads_existing_entry(self):
        flow = self.flow("reconfigure")
        form = await flow.async_step_reconfigure()
        self.assertEqual(form["step_id"], "reconfigure")
        result = await flow.async_step_reconfigure({
            "username": "test-user", "password": "new-test-password",
        })
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assert_repaired(result)

    async def test_adding_same_endpoint_repairs_instead_of_creating_duplicate(self):
        self.entry.data = self.config | {"host": "192.0.2.10/"}
        flow = self.flow("user")
        result = await flow.async_step_user(self.config | {"password": "new-test-password"})
        self.assert_repaired(result)

    async def test_manual_repair_clears_an_older_reauth_flow(self):
        self.entry.async_get_active_flows.return_value = [
            {"flow_id": "old-reauth"}, {"flow_id": "repair-flow"},
        ]
        flow = self.flow("reconfigure")
        await flow.async_step_reconfigure({"username": "test-user", "password": "new-test-password"})
        self.hass.config_entries.flow.async_abort.assert_called_once_with("old-reauth")

    async def test_failed_credentials_never_overwrite_or_reload_entry(self):
        for error, expected in ((AuthenticationError("Rejected"), "invalid_auth"),
                                (MinerApiError("Offline"), "cannot_connect")):
            with self.subTest(error=expected):
                self.api.async_get_data.side_effect = error
                flow = self.flow("reconfigure")
                result = await flow.async_step_reconfigure({
                    "username": "test-user", "password": "bad-test-password",
                })
                self.assertEqual(result["step_id"], "reconfigure")
                self.assertEqual(result["errors"], {"base": expected})
                self.hass.config_entries.async_update_entry.assert_not_called()
                self.hass.config_entries.async_schedule_reload.assert_not_called()
                self.assertEqual(self.entry.data["password"], "old-test-password")

    async def test_same_credentials_still_reload_a_stuck_entry(self):
        self.hass.config_entries.async_update_entry.return_value = False
        flow = self.flow("reconfigure")
        result = await flow.async_step_reconfigure({
            "username": "test-user", "password": "old-test-password",
        })
        self.assert_repaired(result, "old-test-password")

    async def test_other_endpoint_does_not_update_existing_entry(self):
        flow = self.flow("user")
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = Mock()
        result = await flow.async_step_user(self.config | {"host": "http://192.0.2.20"})
        self.assertEqual(result["type"], "create_entry")
        self.hass.config_entries.async_update_entry.assert_not_called()
        self.hass.config_entries.async_schedule_reload.assert_not_called()
