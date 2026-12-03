"""Show each drink in the logbook."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.logbook import LOGBOOK_ENTRY_MESSAGE, LOGBOOK_ENTRY_NAME
from homeassistant.core import Event, HomeAssistant, callback

from .const import DOMAIN, EVENT_SIP

SOURCES = {
    "bottle": "from the bottle",
    "cloud": "from the HidrateSpark app",
    "manual": "logged by hand",
}


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, Any]]], None],
) -> None:
    @callback
    def describe(event: Event) -> dict[str, Any]:
        data = event.data
        source = SOURCES.get(data.get("source"), "")
        return {
            LOGBOOK_ENTRY_NAME: data.get("name", "HidrateSpark"),
            LOGBOOK_ENTRY_MESSAGE: f"drank {data.get('amount_ml', 0):.0f} mL {source}".rstrip(),
        }

    async_describe_event(DOMAIN, EVENT_SIP, describe)
