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
DEFAULT_GOAL_ML: Final = 2000  # shown until a goal is set or read; never sent
# Off: a sync never overwrites what the bottle holds unless the user asks.
DEFAULT_PUSH_TOTALS: Final = False
DEFAULT_BLE_INTERVAL: Final = 15  # minutes
DEFAULT_CLOUD_INTERVAL: Final = 15  # minutes
MIN_INTERVAL: Final = 5
MAX_INTERVAL: Final = 240

ADVERT_RETRY_SECONDS: Final = 120  # don't retry a failed connect more often than this
MAX_UPLOAD_ATTEMPTS: Final = 10
MAX_RAW_FRAMES: Final = 300

STORAGE_VERSION: Final = 1

# Glow reminders and pacing (options)
CONF_REMINDERS: Final = "reminders"
CONF_WAKE_TIME: Final = "wake_time"
CONF_BED_TIME: Final = "bed_time"
CONF_REMINDER_INTERVAL: Final = "reminder_interval"
CONF_REMINDER_STYLE: Final = "reminder_style"
CONF_REMINDER_ALWAYS: Final = "reminder_always"
CONF_GOAL_GLOW: Final = "goal_glow"

DEFAULT_WAKE_TIME: Final = "07:00:00"
DEFAULT_BED_TIME: Final = "22:00:00"
DEFAULT_REMINDER_INTERVAL: Final = 60  # minutes
DEFAULT_REMINDER_STYLE: Final = "bright"
PACE_MARGIN: Final = 0.05  # "behind" means more than 5% of the goal behind

# Events and actions
EVENT_SIP: Final = "hidrate_hybrid_sip"
SERVICE_LOG_DRINK: Final = "log_drink"
ATTR_AMOUNT: Final = "amount_ml"
ATTR_TIME: Final = "time"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
