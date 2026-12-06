"""Separate network availability from the mining state."""
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity

from .entity import MinerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        MinerBinarySensor(entry.runtime_data, entry.entry_id, "online"),
        MinerBinarySensor(entry.runtime_data, entry.entry_id, "mining"),
    ])


class MinerBinarySensor(MinerEntity, BinarySensorEntity):
    def __init__(self, coordinator, entry_id, kind):
        super().__init__(coordinator, entry_id, kind)
        self.kind = kind
        self._attr_translation_key = kind
        if kind == "online":
            self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
        else:
            self._attr_device_class = BinarySensorDeviceClass.RUNNING

    @property
    def available(self):
        return True if self.kind == "online" else super().available

    @property
    def is_on(self):
        if self.kind == "online":
            return self.coordinator.last_update_success
        return self.coordinator.data.status == "running"
