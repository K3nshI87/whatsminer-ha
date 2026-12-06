"""Constants for Whatsminer Control."""
from homeassistant.const import Platform

DOMAIN = "whatsminer"
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]
DEFAULT_SCAN_INTERVAL = 30
