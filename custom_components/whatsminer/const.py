"""Constants for Whatsminer Control."""
from homeassistant.const import Platform

DOMAIN = "whatsminer"
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SELECT]
DEFAULT_SCAN_INTERVAL = 30
