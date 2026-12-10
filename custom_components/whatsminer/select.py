"""Select power or hashrate profiles offered by this miner's firmware."""
from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .api import AuthenticationError, MinerApiError
from .const import DOMAIN
from .entity import MinerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([MinerProfileSelect(entry.runtime_data, entry.entry_id, mode)
                        for mode in (0, 1)])


class MinerProfileSelect(MinerEntity, SelectEntity):
    _attr_translation_key = "tuning_profile"
    _attr_icon = "mdi:tune"

    def __init__(self, coordinator, entry_id, profile_type=0):
        self.profile_type = profile_type
        key = "tuning_profile" if profile_type == 0 else "hashrate_profile"
        super().__init__(coordinator, entry_id, key)
        self._attr_translation_key = key

    def _offered_profiles(self):
        return {
            (f"{profile.power} W" if self.profile_type == 0 else
             f"{profile.rate / 1000:g} TH/s ({profile.power} W)"): profile.power
            for profile in self.coordinator.data.profiles or ()
            if self.profile_type == 0 or (profile.rate is not None and profile.rate > 0)
        }

    @property
    def options(self):
        return list(self._offered_profiles())

    @property
    def current_option(self):
        power = (self.coordinator.data.profile_power if self.profile_type == 0 else
                 self.coordinator.data.profile_hashrate_power)
        return next((label for label, value in self._offered_profiles().items()
                     if value == power), None)

    @property
    def available(self):
        return super().available and bool(self._offered_profiles())

    async def async_select_option(self, option):
        profiles = self._offered_profiles()
        if option not in profiles:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_profile")
        try:
            if self.profile_type == 0:
                await self.coordinator.api.async_apply_profile(profiles[option])
            else:
                await self.coordinator.api.async_apply_profile(profiles[option], profile_type=1)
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
