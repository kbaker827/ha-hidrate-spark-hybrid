"""Diagnostics: enough to debug a decode without leaking the account."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_ADDRESS, CONF_INSTALLATION_ID, CONF_SESSION_TOKEN, CONF_USER_ID
from .coordinator import HidrateConfigEntry

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_SESSION_TOKEN,
    CONF_USER_ID,
    CONF_INSTALLATION_ID,
    CONF_ADDRESS,
    "serial",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HidrateConfigEntry
) -> dict[str, Any]:
    c = entry.runtime_data
    snap = c.cloud_snapshot
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "bottle": async_redact_data(dict(c.bottle_meta), TO_REDACT),
        "characteristics": sorted(c.bottle_info.characteristics)
        if c.bottle_info
        else None,
        "bottle_error": c.bottle_error,
        "cloud_error": c.cloud_error,
        # The cloud schema isn't documented: these key lists show which fields exist.
        "cloud_day_keys": snap.day.raw_keys if snap and snap.day else None,
        "cloud_user_keys": snap.user_keys if snap else None,
        "recent_raw_frames": c.raw_frames[-30:],
        "recent_sips": [
            {k: v for k, v in s.to_dict().items() if k not in ("client_id",)}
            for s in c.ledger.sips[-30:]
        ],
    }
