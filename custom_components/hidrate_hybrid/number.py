"""The local daily goal."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HidrateConfigEntry
from .entity import HidrateEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HidrateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([HidrateGoal(entry.runtime_data, "goal")])


class HidrateGoal(HidrateEntity, NumberEntity):
    """Used whenever the cloud doesn't supply a goal."""

    _attr_device_class = NumberDeviceClass.VOLUME
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_native_min_value = 250
    _attr_native_max_value = 6000
    _attr_native_step = 50
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def native_value(self) -> float:
        return self.coordinator.local_goal_ml

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_goal(value)
