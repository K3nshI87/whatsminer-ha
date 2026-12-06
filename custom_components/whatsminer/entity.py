"""Shared device identity; never expose raw API responses or tokens."""
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MinerCoordinator


class MinerEntity(CoordinatorEntity[MinerCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: MinerCoordinator, entry_id: str, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            manufacturer="MicroBT",
            model=coordinator.data.model,
            sw_version=coordinator.data.version,
            name=f"Whatsminer {coordinator.api.host}",
            configuration_url=coordinator.api.base_url,
        )
