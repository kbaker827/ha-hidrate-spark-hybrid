"""Glow colour (bottle only). Some bottles won't glow on Find until a colour is set."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HidrateConfigEntry
from .entity import HidrateEntity
from .protocol import GLOW_COLOURS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HidrateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if entry.runtime_data.has_bottle:
        async_add_entities([HidrateGlowColour(entry.runtime_data, "glow_colour")])


class HidrateGlowColour(HidrateEntity, SelectEntity):
    _attr_options = list(GLOW_COLOURS)
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def current_option(self) -> str | None:
        return self.coordinator.glow_colour

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_colour(option)
