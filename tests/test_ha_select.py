"""Profile selection with real HA entity classes and mocked device commands."""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

HAS_HOME_ASSISTANT = importlib.util.find_spec("homeassistant") is not None
if HAS_HOME_ASSISTANT:
    from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

    from custom_components.whatsminer.api import AuthenticationError, MinerApiError
    from custom_components.whatsminer.metrics import parse_metrics
    from custom_components.whatsminer.select import NOT_SELECTED, MinerProfileSelect, async_setup_entry


@unittest.skipUnless(HAS_HOME_ASSISTANT, "Home Assistant is installed in the dedicated CI job")
class ProfileSelectTest(unittest.IsolatedAsyncioTestCase):
    def data(self, power="2000", mode="0", profiles=True):
        return parse_metrics({"miner_status": "running", "power": 3333}, {"values": []},
                             profiles={"profiles": [{"power": 2000}, {"power": 3450}]} if profiles else None,
                             profile_state={"power": power, "type": mode})

    async def asyncSetUp(self):
        self.coordinator = SimpleNamespace(
            data=self.data(), last_update_success=True,
            api=SimpleNamespace(host="miner.example", base_url="http://miner.example",
                                async_apply_profile=AsyncMock()),
            config_entry=SimpleNamespace(async_start_reauth=Mock()),
            async_request_refresh=AsyncMock(),
        )
        self.entity = MinerProfileSelect(self.coordinator, "test-entry")

    async def test_setup_preserves_power_entity_and_adds_hashrate(self):
        add = Mock()
        await async_setup_entry(None, SimpleNamespace(runtime_data=self.coordinator,
                                                      entry_id="test-entry"), add)
        entities = add.call_args.args[0]
        self.assertEqual([entity.unique_id for entity in entities],
                         ["test-entry_tuning_profile", "test-entry_hashrate_profile"])

    async def test_hashrate_options_readback_and_apply(self):
        self.coordinator.data = parse_metrics(
            {"miner_status": "running"}, {"values": []},
            profiles={"profiles": [{"power": 3425, "rate": 103796},
                                    {"power": 3450, "rate": 104545}]},
            profile_state={"power": "3425", "type": "1", "tune_value": "103796 GH/s"},
        )
        entity = MinerProfileSelect(self.coordinator, "test-entry", 1)
        self.assertEqual(entity.options, ["103.796 TH/s (3425 W)", "104.545 TH/s (3450 W)"])
        self.assertEqual(entity.current_option, "103.796 TH/s (3425 W)")
        self.assertEqual(self.entity.current_option, NOT_SELECTED)
        self.assertTrue(entity.available)
        await entity.async_select_option("104.545 TH/s (3450 W)")
        self.coordinator.api.async_apply_profile.assert_awaited_once_with(3450, profile_type=1)
        self.coordinator.async_request_refresh.assert_awaited_once()
        self.assertEqual(entity.current_option, "103.796 TH/s (3425 W)")
        with self.assertRaises(ServiceValidationError):
            await entity.async_select_option("100 TH/s")
        self.assertEqual(self.coordinator.api.async_apply_profile.await_count, 1)

    async def test_missing_hashrates_only_disables_hashrate_selection(self):
        entity = MinerProfileSelect(self.coordinator, "test-entry", 1)
        self.assertFalse(entity.available)
        self.assertEqual(entity.options, [])
        self.assertIsNone(entity.current_option)
        self.assertTrue(self.entity.available)
        self.coordinator.data = self.data(mode="2")
        self.assertIsNone(entity.current_option)
        self.assertEqual(self.entity.current_option, NOT_SELECTED)

    async def test_placeholder_is_display_only_and_never_resets_profile(self):
        self.coordinator.data = self.data(mode="1")
        self.assertEqual(self.entity.current_option, NOT_SELECTED)
        self.assertEqual(self.entity.options, [NOT_SELECTED, "2000 W", "3450 W"])
        await self.entity.async_select_option(NOT_SELECTED)
        self.coordinator.api.async_apply_profile.assert_not_awaited()
        self.coordinator.async_request_refresh.assert_not_awaited()
        await self.entity.async_select_option("3450 W")
        self.coordinator.api.async_apply_profile.assert_awaited_once_with(3450)
        # Until the device confirms its mode, the placeholder remains selected.
        self.assertEqual(self.entity.current_option, NOT_SELECTED)
        self.coordinator.data = self.data("3450", "0")
        self.assertEqual(self.entity.current_option, "3450 W")
        self.assertNotIn(NOT_SELECTED, self.entity.options)
        with self.assertRaises(ServiceValidationError):
            await self.entity.async_select_option(NOT_SELECTED)
        self.assertEqual(self.coordinator.api.async_apply_profile.await_count, 1)

    async def test_hashrate_placeholder_and_unavailable_catalog(self):
        self.coordinator.data = parse_metrics(
            {"miner_status": "running"}, {"values": []},
            profiles={"profiles": [{"power": 3425, "rate": 103796}]},
            profile_state={"power": "3425", "type": "0"},
        )
        entity = MinerProfileSelect(self.coordinator, "test-entry", 1)
        self.assertEqual(entity.current_option, NOT_SELECTED)
        self.assertIn(NOT_SELECTED, entity.options)
        await entity.async_select_option(NOT_SELECTED)
        self.coordinator.api.async_apply_profile.assert_not_awaited()
        self.coordinator.data = self.data(profiles=False)
        self.assertFalse(entity.available)
        self.assertIsNone(entity.current_option)
        self.assertEqual(entity.options, [])

    async def test_options_and_current_profile_follow_device(self):
        self.assertEqual(self.entity.options, ["2000 W", "3450 W"])
        self.assertEqual(self.entity.current_option, "2000 W")
        self.assertTrue(self.entity.available)
        self.coordinator.data = self.data("3450")
        self.assertEqual(self.entity.current_option, "3450 W")
        self.assertEqual(self.entity.unique_id, "test-entry_tuning_profile")

    async def test_apply_refreshes_without_optimistic_state(self):
        await self.entity.async_select_option("3450 W")
        self.coordinator.api.async_apply_profile.assert_awaited_once_with(3450)
        self.coordinator.async_request_refresh.assert_awaited_once()
        self.assertEqual(self.entity.current_option, "2000 W")

    async def test_unoffered_option_never_sends_command(self):
        with self.assertRaises(ServiceValidationError):
            await self.entity.async_select_option("9999 W")
        self.coordinator.api.async_apply_profile.assert_not_awaited()

    async def test_missing_profiles_or_unsupported_current_type(self):
        self.coordinator.data = self.data(mode="1")
        self.assertEqual(self.entity.current_option, NOT_SELECTED)
        self.coordinator.data = self.data(profiles=False)
        self.assertFalse(self.entity.available)
        self.assertEqual(self.entity.options, [])

    async def test_failure_does_not_change_selection_or_repeat(self):
        self.coordinator.api.async_apply_profile.side_effect = MinerApiError("No confirmation")
        with self.assertRaises(HomeAssistantError):
            await self.entity.async_select_option("3450 W")
        self.coordinator.api.async_apply_profile.assert_awaited_once_with(3450)
        self.coordinator.async_request_refresh.assert_not_awaited()
        self.assertEqual(self.entity.current_option, "2000 W")

    async def test_auth_failure_requests_reauth(self):
        self.entity.hass = object()
        self.coordinator.api.async_apply_profile.side_effect = AuthenticationError("Rejected")
        with self.assertRaises(HomeAssistantError):
            await self.entity.async_select_option("3450 W")
        self.coordinator.config_entry.async_start_reauth.assert_called_once_with(self.entity.hass)
