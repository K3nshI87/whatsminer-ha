"""Poll a miner with a single shared coordinator."""
from datetime import timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthenticationError, MinerApi, MinerApiError
from .metrics import MinerData

_LOGGER = logging.getLogger(__name__)


class MinerCoordinator(DataUpdateCoordinator[MinerData]):
    def __init__(self, hass: HomeAssistant, api: MinerApi, interval: int, entry) -> None:
        super().__init__(hass, _LOGGER, name="Whatsminer Контроль",
                         config_entry=entry,
                         update_interval=timedelta(seconds=interval))
        self.api = api

    async def _async_update_data(self) -> MinerData:
        try:
            return await self.api.async_get_data()
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed("Miner authentication failed") from err
        except (MinerApiError, ValueError) as err:
            raise UpdateFailed("Could not read miner metrics") from err
