"""Exercise control buttons against real HA classes without contacting devices."""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

HAS_HOME_ASSISTANT = importlib.util.find_spec("homeassistant") is not None

if HAS_HOME_ASSISTANT:
    from homeassistant.components.button import ButtonDeviceClass
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.whatsminer.api import AuthenticationError, MinerApiError
    from custom_components.whatsminer.button import MinerButton, async_setup_entry
    from custom_components.whatsminer.metrics import parse_metrics


@unittest.skipUnless(HAS_HOME_ASSISTANT, "Home Assistant is installed in the dedicated CI job")
class HomeAssistantButtonTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = SimpleNamespace(
            host="miner.example", base_url="http://miner.example", async_command=AsyncMock(),
        )
        self.entry = SimpleNamespace(async_start_reauth=Mock())
        self.coordinator = SimpleNamespace(
            api=self.api, config_entry=self.entry, last_update_success=True,
            data=parse_metrics({"miner_status": "stopped"}, {"values": []}),
            async_request_refresh=AsyncMock(),
        )

    async def test_platform_adds_four_unique_buttons_without_sending_commands(self):
        added = []
        entry = SimpleNamespace(runtime_data=self.coordinator, entry_id="test-entry")
        await async_setup_entry(None, entry, added.extend)
        self.assertEqual({button.command for button in added}, {"start", "stop", "reboot", "clear_errors"})
        self.assertEqual(len({button.unique_id for button in added}), 4)
        self.api.async_command.assert_not_awaited()
        for button in added:
            self.assertTrue(button.available)
            self.assertEqual(button.device_info["identifiers"], {("whatsminer", "test-entry")})
            self.assertEqual(button.device_class,
                             ButtonDeviceClass.RESTART if button.command == "reboot" else None)

    async def test_press_sends_one_command_and_refreshes(self):
        for command in ("start", "stop", "reboot", "clear_errors"):
            with self.subTest(command=command):
                self.api.async_command.reset_mock()
                self.coordinator.async_request_refresh.reset_mock()
                button = MinerButton(self.coordinator, "test-entry", command)
                await button.async_press()
                self.api.async_command.assert_awaited_once_with(command)
                self.coordinator.async_request_refresh.assert_awaited_once()

    async def test_failed_command_is_reported_without_refresh_or_retry(self):
        self.api.async_command.side_effect = MinerApiError("No confirmation")
        button = MinerButton(self.coordinator, "test-entry", "reboot")
        with self.assertRaises(HomeAssistantError) as error:
            await button.async_press()
        self.assertEqual(error.exception.translation_key, "command_failed")
        self.api.async_command.assert_awaited_once_with("reboot")
        self.coordinator.async_request_refresh.assert_not_awaited()

    async def test_auth_failure_starts_reauth(self):
        self.api.async_command.side_effect = AuthenticationError("Rejected")
        button = MinerButton(self.coordinator, "test-entry", "start")
        button.hass = object()
        with self.assertRaises(HomeAssistantError) as error:
            await button.async_press()
        self.assertEqual(error.exception.translation_key, "command_auth_failed")
        self.entry.async_start_reauth.assert_called_once_with(button.hass)
        self.coordinator.async_request_refresh.assert_not_awaited()

    async def test_start_stays_available_when_mining_is_stopped(self):
        button = MinerButton(self.coordinator, "test-entry", "start")
        self.assertTrue(button.available)
        self.coordinator.last_update_success = False
        self.assertFalse(button.available)
