"""Hashrate, power, status and chip temperature extrema per board."""
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfPower, UnitOfTemperature
from homeassistant.core import callback

from .entity import MinerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities([
        MinerSensor(coordinator, entry.entry_id, "hashrate"),
        MinerSensor(coordinator, entry.entry_id, "power"),
        MinerSensor(coordinator, entry.entry_id, "status"),
        MinerSensor(coordinator, entry.entry_id, "average_minimum_temperature"),
        MinerSensor(coordinator, entry.entry_id, "average_maximum_temperature"),
        MinerSensor(coordinator, entry.entry_id, "errors"),
    ])
    known = set()

    @callback
    def discover_boards():
        if not coordinator.last_update_success:
            return
        added = set(coordinator.data.boards) - known
        known.update(added)
        async_add_entities([
            MinerSensor(coordinator, entry.entry_id, kind, board)
            for board in sorted(added) for kind in ("minimum", "maximum")
        ])

    discover_boards()
    entry.async_on_unload(coordinator.async_add_listener(discover_boards))


class MinerSensor(MinerEntity, SensorEntity):
    # Text sensors have no units. HA only annotates this attribute, so our
    # unit property must have a default before the entity is registered.
    _attr_native_unit_of_measurement: str | None = None

    def __init__(self, coordinator, entry_id, kind, board=None):
        key = kind if board is None else f"board_{board}_{kind}"
        super().__init__(coordinator, entry_id, key)
        self.kind, self.board = kind, board
        if board is not None:
            self._attr_translation_key = f"temperature_{kind}"
            self._attr_translation_placeholders = {"board": str(board + 1)}
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
        else:
            self._attr_translation_key = kind
        if kind in ("average_minimum_temperature", "average_maximum_temperature"):
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_suggested_display_precision = 1
        if kind == "power":
            self._attr_native_unit_of_measurement = UnitOfPower.WATT
            self._attr_device_class = SensorDeviceClass.POWER
        if kind == "errors":
            self._attr_icon = "mdi:alert-circle-outline"
        if kind not in ("status", "errors"):
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_unit_of_measurement(self):
        if self.kind == "hashrate":
            return self.coordinator.data.rate_unit
        return self._attr_native_unit_of_measurement

    @property
    def native_value(self):
        data = self.coordinator.data
        if self.board is not None:
            temperatures = data.boards.get(self.board)
            return getattr(temperatures, self.kind) if temperatures else None
        return getattr(data, self.kind)

    @property
    def available(self):
        return super().available and self.native_value is not None

    @property
    def extra_state_attributes(self):
        if self.kind != "errors" or self.coordinator.data.error_details is None:
            return None
        errors = self.coordinator.data.error_details
        return {
            "error_count": len(errors),
            "errors": [
                {"code": error.code, "reason": error.reason, "timestamp": error.timestamp}
                for error in errors
            ],
        }
