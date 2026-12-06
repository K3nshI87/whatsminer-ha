"""Whatsminer Контроль custom integration."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant

from .api import MinerApi
from .const import DEFAULT_SCAN_INTERVAL, PLATFORMS
from .coordinator import MinerCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = MinerApi(dict(entry.data))
    coordinator = MinerCoordinator(hass, api, entry.data.get("scan_interval", DEFAULT_SCAN_INTERVAL), entry)
    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await api.async_close()
        raise
    async def close_on_stop(event):
        await api.async_close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, close_on_stop))
    entry.async_on_unload(lambda: hass.async_create_task(api.async_close()))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.api.async_close()
        return True
    return False
