"""Exercise our entities against real HA classes in the Linux HA CI job."""
import importlib.util
from types import SimpleNamespace
import unittest

HAS_HOME_ASSISTANT = importlib.util.find_spec("homeassistant") is not None

if HAS_HOME_ASSISTANT:
    from custom_components.whatsminer.metrics import parse_metrics
    from custom_components.whatsminer.sensor import MinerSensor


@unittest.skipUnless(HAS_HOME_ASSISTANT, "Home Assistant is installed in the dedicated CI job")
class HomeAssistantSensorTest(unittest.TestCase):
    def setUp(self):
        self.info = {"miner_status": "running", "real_hash_rate": 200,
                     "rate_unit": "TH/s", "power": 4000}
        self.temps = {"values": [[60, 75], [61, 76], [62, 77]]}
        self.coordinator = SimpleNamespace(
            data=parse_metrics(self.info, self.temps, {"error-code": []}),
            api=SimpleNamespace(host="miner.example", base_url="http://miner.example"),
            last_update_success=True,
        )

    def sensor(self, kind, board=None):
        return MinerSensor(self.coordinator, "test-entry", kind, board)

    def test_text_sensors_have_no_units_or_numeric_state_class(self):
        for kind, expected in (("status", "running"), ("errors", "Ошибок нет")):
            with self.subTest(kind=kind):
                sensor = self.sensor(kind)
                # HA reads units while preparing an entity, before writing state.
                # This raised AttributeError for both text sensors in v0.1.6.
                self.assertIsNone(sensor.native_unit_of_measurement)
                self.assertIsNone(sensor.state_class)
                self.assertEqual(sensor.native_value, expected)
                self.assertTrue(sensor.available)

    def test_error_details_are_available_on_the_entity(self):
        self.coordinator.data = parse_metrics(self.info, self.temps, {"error-code": [{
            "269": "2026-01-02 03:04:05", "reason": "Power input over-current warning",
        }]})
        sensor = self.sensor("errors")
        self.assertIsNone(sensor.native_unit_of_measurement)
        self.assertEqual(sensor.native_value, "269: Power input over-current warning")
        self.assertEqual(sensor.extra_state_attributes, {
            "error_count": 1,
            "errors": [{"code": "269", "reason": "Power input over-current warning",
                        "timestamp": "2026-01-02 03:04:05"}],
        })

    def test_missing_error_data_only_makes_error_sensor_unavailable(self):
        self.coordinator.data = parse_metrics(self.info, self.temps)
        self.assertFalse(self.sensor("errors").available)
        self.assertIsNone(self.sensor("errors").native_unit_of_measurement)
        self.assertTrue(self.sensor("power").available)

    def test_numeric_units_are_preserved(self):
        for kind, board, unit in (("hashrate", None, "TH/s"), ("power", None, "W"),
                                  ("minimum", 0, "°C"), ("maximum", 0, "°C"),
                                  ("average_minimum_temperature", None, "°C"),
                                  ("average_maximum_temperature", None, "°C")):
            with self.subTest(kind=kind):
                sensor = self.sensor(kind, board)
                self.assertEqual(sensor.native_unit_of_measurement, unit)
                self.assertEqual(sensor.state_class, "measurement")
                self.assertTrue(sensor.available)
