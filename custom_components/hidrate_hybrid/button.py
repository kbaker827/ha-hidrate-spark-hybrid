"""Buttons: sync now, find bottle, calibrate."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HidrateConfigEntry, HidrateCoordinator
from .entity import HidrateEntity


@dataclass(frozen=True, kw_only=True)
class HidrateButtonDescription(ButtonEntityDescription):
    press: Callable[[HidrateCoordinator], Awaitable[object]]
    needs_bottle: bool = False
    needs_upload: bool = False


BUTTONS: tuple[HidrateButtonDescription, ...] = (
    HidrateButtonDescription(key="sync_now", press=lambda c: c.async_sync_now()),
    HidrateButtonDescription(
        key="find_bottle",
        press=lambda c: c.async_bottle_command(lambda s: s.glow("flash")),
        needs_bottle=True,
    ),
    HidrateButtonDescription(
        key="calibrate_empty",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        press=lambda c: c.async_bottle_command(lambda s: s.calibrate("empty")),
        needs_bottle=True,
    ),
    HidrateButtonDescription(
        key="calibrate_full",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        press=lambda c: c.async_bottle_command(lambda s: s.calibrate("full")),
        needs_bottle=True,
    ),
    HidrateButtonDescription(
        key="retry_failed_uploads",
        entity_category=EntityCategory.DIAGNOSTIC,
        press=lambda c: c.async_retry_failed_uploads(),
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
        HidrateButton(c, d)
        for d in BUTTONS
        if (c.has_bottle or not d.needs_bottle)
        and (c.upload_enabled or not d.needs_upload)
    )


class HidrateButton(HidrateEntity, ButtonEntity):
    entity_description: HidrateButtonDescription

    def __init__(
        self, coordinator: HidrateCoordinator, description: HidrateButtonDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.entity_description.press(self.coordinator)
