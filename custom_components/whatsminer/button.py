"""Explicit miner controls, using the same private session as the sensors."""
from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.exceptions import HomeAssistantError

from .api import AuthenticationError, MinerApiError
from .const import DOMAIN
from .entity import MinerEntity

BUTTON_ICONS = {
    "start": "mdi:play",
    "stop": "mdi:stop",
    "reboot": "mdi:restart",
    "clear_errors": "mdi:notification-clear-all",
}


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        MinerButton(entry.runtime_data, entry.entry_id, command)
        for command in BUTTON_ICONS
    ])


class MinerButton(MinerEntity, ButtonEntity):
    def __init__(self, coordinator, entry_id, command):
        super().__init__(coordinator, entry_id, f"button_{command}")
        self.command = command
        self._attr_translation_key = command
        self._attr_icon = BUTTON_ICONS[command]
        if command == "reboot":
            self._attr_device_class = ButtonDeviceClass.RESTART

    async def async_press(self):
        try:
            await self.coordinator.api.async_command(self.command)
        except AuthenticationError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_auth_failed"
            ) from err
        except MinerApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from err
        await self.coordinator.async_request_refresh()
