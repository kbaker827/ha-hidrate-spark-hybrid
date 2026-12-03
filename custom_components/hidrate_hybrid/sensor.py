"""Sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import HidrateConfigEntry, HidrateCoordinator, HidrateData
from .entity import HidrateEntity


@dataclass(frozen=True, kw_only=True)
class HidrateSensorDescription(SensorEntityDescription):
    value: Callable[[HidrateData], Any]
    attrs: Callable[[HidrateData], dict[str, Any]] | None = None
    needs_bottle: bool = False
    needs_cloud: bool = False
    needs_upload: bool = False
    daily: bool = False  # counts from local midnight (state class TOTAL)


SENSORS: tuple[HidrateSensorDescription, ...] = (
    HidrateSensorDescription(
        key="water_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        # Not TOTAL_INCREASING: a sip deleted in the app lowers today's total,
        # which statistics would otherwise read as a reset and count twice.
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=0,
        value=lambda d: d.today_ml,
        daily=True,
    ),
    HidrateSensorDescription(
        key="goal_progress",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value=lambda d: d.progress,
    ),
    HidrateSensorDescription(
        key="daily_goal",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=0,
        value=lambda d: d.goal_ml,
        attrs=lambda d: {"source": d.goal_source},
    ),
    HidrateSensorDescription(
        key="left_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=0,
        value=lambda d: round(max(0.0, d.goal_ml - d.today_ml), 1),
    ),
    HidrateSensorDescription(
        key="sips_today",
        state_class=SensorStateClass.TOTAL,
        value=lambda d: d.sips_today,
        daily=True,
    ),
    HidrateSensorDescription(
        key="last_sip_amount",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=0,
        value=lambda d: d.last_sip.amount_ml if d.last_sip else None,
        attrs=lambda d: {"source": d.last_sip.source} if d.last_sip else {},
    ),
    HidrateSensorDescription(
        key="last_sip_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda d: d.last_sip.time if d.last_sip else None,
    ),
    HidrateSensorDescription(
        key="water_yesterday",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=0,
        value=lambda d: d.yesterday_ml,
    ),
    HidrateSensorDescription(
        key="average_7_days",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value=lambda d: d.average_7d_ml,
    ),
    HidrateSensorDescription(
        key="goal_streak",
        native_unit_of_measurement="d",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda d: d.streak,
        attrs=lambda d: {"best": d.best_streak},
    ),
    HidrateSensorDescription(
        key="water_left",
        device_class=SensorDeviceClass.VOLUME_STORAGE,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value=lambda d: d.left_ml,
        needs_bottle=True,
    ),
    HidrateSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda d: d.battery,
        needs_bottle=True,
    ),
    HidrateSensorDescription(
        key="bottle_last_sync",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda d: d.bottle_last_sync,
        attrs=lambda d: {"last_error": d.bottle_error},
        needs_bottle=True,
    ),
    HidrateSensorDescription(
        key="cloud_last_sync",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda d: d.cloud_last_sync,
        attrs=lambda d: {"last_error": d.cloud_error},
        needs_cloud=True,
    ),
    HidrateSensorDescription(
        key="cloud_total_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda d: d.cloud_total_ml,
        needs_cloud=True,
    ),
    HidrateSensorDescription(
        key="pending_uploads",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda d: d.pending_uploads,
        attrs=lambda d: {"failed": d.failed_uploads},
        needs_upload=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HidrateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    c = entry.runtime_data
    async_add_entities(
        HidrateSensor(c, d)
        for d in SENSORS
        if (not d.needs_bottle or c.has_bottle)
        and (not d.needs_cloud or c.has_cloud)
        and (not d.needs_upload or c.upload_enabled)
    )


class HidrateSensor(HidrateEntity, SensorEntity):
    entity_description: HidrateSensorDescription

    def __init__(
        self, coordinator: HidrateCoordinator, description: HidrateSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.coordinator.data)

    @property
    def last_reset(self) -> datetime | None:
        if not self.entity_description.daily:
            return None
        return dt_util.start_of_local_day()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs is None:
            return None
        return self.entity_description.attrs(self.coordinator.data)
