"""Select a power profile offered by this miner's firmware."""
from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .api import AuthenticationError, MinerApiError
from .const import DOMAIN
from .entity import MinerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([MinerProfileSelect(entry.runtime_data, entry.entry_id)])


class MinerProfileSelect(MinerEntity, SelectEntity):
    _attr_translation_key = "tuning_profile"
    _attr_icon = "mdi:tune"

    def __init__(self, coordinator, entry_id):
        super().__init__(coordinator, entry_id, "tuning_profile")

    @property
    def options(self):
        return [f"{profile.power} W" for profile in self.coordinator.data.profiles or ()]

    @property
    def current_option(self):
        value = f"{self.coordinator.data.profile_power} W"
        return value if value in self.options else None

    @property
    def available(self):
        return super().available and bool(self.coordinator.data.profiles)

    async def async_select_option(self, option):
        profiles = {f"{profile.power} W": profile.power
                    for profile in self.coordinator.data.profiles or ()}
        if option not in profiles:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_profile")
        try:
            await self.coordinator.api.async_apply_profile(profiles[option])
        except AuthenticationError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_auth_failed"
            ) from err
        except MinerApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from err
        # Current option follows device readback, not the requested/measured power.
        await self.coordinator.async_request_refresh()
