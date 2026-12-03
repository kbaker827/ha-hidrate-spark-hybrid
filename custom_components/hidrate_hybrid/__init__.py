"""HidrateSpark smart bottles over local Bluetooth, the HidrateSpark cloud, or both."""

from __future__ import annotations

from datetime import timedelta

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_AMOUNT,
    ATTR_CONFIG_ENTRY_ID,
    ATTR_TIME,
    DOMAIN,
    SERVICE_LOG_DRINK,
    STORAGE_VERSION,
)
from .coordinator import HidrateConfigEntry, HidrateCoordinator
from .entity import device_info

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

LOG_DRINK_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_AMOUNT): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=3000)
        ),
        vol.Optional(ATTR_TIME): cv.datetime,
    }
)

# How far back a drink can be logged. Older days' totals are already settled.
MAX_LOG_AGE = timedelta(days=7)


def _pick_entry(hass: HomeAssistant, entry_id: str | None) -> HidrateCoordinator:
    entries = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED
    ]
    if entry_id:
        entries = [e for e in entries if e.entry_id == entry_id]
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_entry"
        )
    if len(entries) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="pick_entry"
        )
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def log_drink(call: ServiceCall) -> ServiceResponse:
        coordinator = _pick_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        when = call.data.get(ATTR_TIME)
        if when is not None:
            # A time picked in the UI has no zone: it means local time.
            when = dt_util.as_local(when)
            now = dt_util.utcnow()
            if when > now + timedelta(minutes=1):
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="time_in_future"
                )
            if when < now - MAX_LOG_AGE:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="time_too_old"
                )
        sip = await coordinator.async_log_drink(call.data[ATTR_AMOUNT], when)
        return {
            "amount_ml": sip.amount_ml,
            "time": sip.time.isoformat(),
            "today_ml": coordinator.data.today_ml,
        }

    hass.services.async_register(
        DOMAIN,
        SERVICE_LOG_DRINK,
        log_drink,
        schema=LOG_DRINK_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HidrateConfigEntry) -> bool:
    coordinator = HidrateCoordinator(hass, entry)
    await coordinator.async_load()
    # Register the device first, so events from the first sync carry its id.
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **device_info(coordinator)
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_start_advert_listener())
    entry.async_on_unload(coordinator.async_start_midnight_listener())
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: HidrateConfigEntry
) -> None:
    # This listener also fires when the integration itself saves data (a new
    # cloud session token, the bottle's new address). Only options need a reload.
    if dict(entry.options) != entry.runtime_data.options_snapshot:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HidrateConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: HidrateConfigEntry) -> None:
    """Delete the saved sips and settings along with the entry."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
