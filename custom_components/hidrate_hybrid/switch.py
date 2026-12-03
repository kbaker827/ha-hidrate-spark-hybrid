"""Glow on every sip (bottle only)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HidrateConfigEntry
from .entity import HidrateEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HidrateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if entry.runtime_data.has_bottle:
        async_add_entities([HidrateSipGlow(entry.runtime_data, "sip_glow")])


class HidrateSipGlow(HidrateEntity, SwitchEntity):
    """The bottle can't report this setting, so the state is the last one sent."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_assumed_state = True

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.sip_glow

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_sip_glow(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_sip_glow(False)
