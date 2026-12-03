"""Binary sensors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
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
    c = entry.runtime_data
    entities: list[BinarySensorEntity] = [HidrateBehindPace(c, "behind_pace")]
    if c.has_bottle:
        entities += [
            HidrateCharging(c, "charging"),
            HidrateNeedsCalibration(c, "needs_calibration"),
        ]
    async_add_entities(entities)


class HidrateBehindPace(HidrateEntity, BinarySensorEntity):
    """On when today's total is behind an even pace from wake time to bedtime."""

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.behind

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.coordinator.data
        expected = d.expected_ml or 0.0
        return {
            "expected_ml": d.expected_ml,
            "behind_by_ml": round(max(0.0, expected - d.today_ml), 1),
        }


class HidrateCharging(HidrateEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.charging


class HidrateNeedsCalibration(HidrateEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.needs_calibration
