"""Constants for the HidrateSpark Hybrid integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "hidrate_hybrid"
MANUFACTURER: Final = "Hidrate"

CONF_MODE: Final = "mode"
MODE_BLUETOOTH: Final = "bluetooth"
MODE_CLOUD: Final = "cloud"
MODE_HYBRID: Final = "hybrid"

CONF_ADDRESS: Final = "address"
CONF_LOCAL_NAME: Final = "local_name"
CONF_INSTALLATION_ID: Final = "installation_id"
CONF_USER_ID: Final = "user_id"
CONF_SESSION_TOKEN: Final = "session_token"

# Options
CONF_BOTTLE_ML: Final = "bottle_ml"
CONF_BLE_INTERVAL: Final = "ble_interval"
CONF_CLOUD_INTERVAL: Final = "cloud_interval"
CONF_UPLOAD: Final = "upload_to_cloud"
CONF_PUSH_TOTALS: Final = "push_totals"

DEFAULT_BOTTLE_ML: Final = 621  # the common 21 oz PRO / Steel
DEFAULT_GOAL_ML: Final = 2000
DEFAULT_BLE_INTERVAL: Final = 15  # minutes
DEFAULT_CLOUD_INTERVAL: Final = 15  # minutes
MIN_INTERVAL: Final = 5
MAX_INTERVAL: Final = 240

ADVERT_RETRY_SECONDS: Final = 120  # don't retry a failed connect more often than this
MAX_UPLOAD_ATTEMPTS: Final = 10
MAX_RAW_FRAMES: Final = 300

STORAGE_VERSION: Final = 1
