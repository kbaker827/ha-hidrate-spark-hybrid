"""Base entity: one device per config entry."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import HidrateCoordinator


def device_info(coordinator: HidrateCoordinator) -> DeviceInfo:
    entry = coordinator.config_entry
    meta = coordinator.bottle_meta
    info = DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        name=entry.title,
        manufacturer=MANUFACTURER,
        model=meta.get("model")
        or (
            "HidrateSpark bottle" if coordinator.has_bottle else "HidrateSpark account"
        ),
        sw_version=meta.get("firmware"),
        serial_number=meta.get("serial"),
    )
    if coordinator.has_bottle and coordinator.address:
        info["connections"] = {(dr.CONNECTION_BLUETOOTH, coordinator.address)}
    return info


class HidrateEntity(CoordinatorEntity[HidrateCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: HidrateCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device_info(coordinator)
