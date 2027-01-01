"""Verify that the HA unload callbacks allow a connection to be reloaded."""
import asyncio
import importlib.util
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

HAS_HOME_ASSISTANT = importlib.util.find_spec("homeassistant") is not None
if HAS_HOME_ASSISTANT:
    from homeassistant.config_entries import ConfigEntry

    from custom_components.whatsminer import async_setup_entry, async_unload_entry


@unittest.skipUnless(HAS_HOME_ASSISTANT, "Home Assistant is installed in the dedicated CI job")
class ReloadTest(unittest.IsolatedAsyncioTestCase):
    async def test_unload_closes_session_and_allows_setup_again(self):
        entry = ConfigEntry(
            data={"host": "http://192.0.2.10"}, discovery_keys=MappingProxyType({}),
            domain="whatsminer", minor_version=1, options=None, source="user",
            subentries_data=None, title="Test miner", unique_id=None, version=1,
        )
        remove_listener = Mock(return_value=None)
        hass = SimpleNamespace(
            bus=SimpleNamespace(async_listen_once=Mock(return_value=remove_listener)),
            config_entries=SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True),
            ),
            data={},
            async_create_task=asyncio.create_task,
            async_create_task_internal=lambda coro, name, eager_start: asyncio.create_task(coro, name=name),
        )
        old_api = SimpleNamespace(async_close=AsyncMock())
        new_api = SimpleNamespace(async_close=AsyncMock())

        def make_coordinator(hass, api, interval, entry):
            return SimpleNamespace(api=api, async_config_entry_first_refresh=AsyncMock())

        with (
            patch("custom_components.whatsminer.MinerApi", side_effect=[old_api, new_api]),
            patch("custom_components.whatsminer.MinerCoordinator", side_effect=make_coordinator),
        ):
            self.assertTrue(await async_setup_entry(hass, entry))
            self.assertTrue(await async_unload_entry(hass, entry))
            await entry._async_process_on_unload(hass)
            old_api.async_close.assert_awaited_once()
            remove_listener.assert_called_once()

            self.assertTrue(await async_setup_entry(hass, entry))
            self.assertIs(entry.runtime_data.api, new_api)
            entry.runtime_data.async_config_entry_first_refresh.assert_awaited_once()
