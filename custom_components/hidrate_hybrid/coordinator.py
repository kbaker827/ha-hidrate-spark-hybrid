"""Keeps one bottle (Bluetooth), one account (cloud), or both, in step."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from bleak.exc import BleakError
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import protocol as p
from .ble import (
    BottleError,
    BottleInfo,
    BottleSession,
    BottleStatus,
    ReceivedFrame,
    connect,
)
from .cloud import (
    CloudAuthError,
    CloudError,
    CloudSnapshot,
    CloudUncertainError,
    HidrateCloud,
)
from .const import (
    ADVERT_RETRY_SECONDS,
    CONF_ADDRESS,
    CONF_BLE_INTERVAL,
    CONF_BOTTLE_ML,
    CONF_CLOUD_INTERVAL,
    CONF_INSTALLATION_ID,
    CONF_LOCAL_NAME,
    CONF_MODE,
    CONF_PUSH_TOTALS,
    CONF_SESSION_TOKEN,
    CONF_UPLOAD,
    CONF_USER_ID,
    DEFAULT_BLE_INTERVAL,
    DEFAULT_BOTTLE_ML,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_GOAL_ML,
    DOMAIN,
    MAX_RAW_FRAMES,
    MAX_UPLOAD_ATTEMPTS,
    MODE_BLUETOOTH,
    MODE_CLOUD,
    MODE_HYBRID,
    STORAGE_VERSION,
)
from .ledger import (
    SOURCE_BOTTLE,
    UPLOAD_ATTEMPTED,
    UPLOAD_DONE,
    UPLOAD_FAILED,
    UPLOAD_NONE,
    UPLOAD_PENDING,
    Ledger,
    Sip,
    make_client_id,
)

_LOGGER = logging.getLogger(__name__)

type HidrateConfigEntry = ConfigEntry["HidrateCoordinator"]


@dataclass
class HidrateData:
    """What the entities show."""

    today_ml: float = 0.0
    goal_ml: float = DEFAULT_GOAL_ML
    goal_source: str = "local"
    sips_today: int = 0
    last_sip: Sip | None = None
    left_ml: float | None = None
    battery: int | None = None
    charging: bool | None = None
    needs_calibration: bool | None = None
    cloud_total_ml: float | None = None
    pending_uploads: int = 0
    failed_uploads: int = 0
    bottle_last_sync: datetime | None = None
    cloud_last_sync: datetime | None = None
    bottle_error: str | None = None
    cloud_error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def progress(self) -> float | None:
        if not self.goal_ml:
            return None
        return round(min(999.0, self.today_ml / self.goal_ml * 100), 1)


def normalise_name(name: str | None) -> str:
    """Strip padding. Case is kept on purpose: some bottles also advertise a
    second identity whose name is in capitals, at another address."""
    return (name or "").split("\x00", 1)[0].strip()


class HidrateCoordinator(DataUpdateCoordinator[HidrateData]):
    """Polls the cloud and the bottle on their own schedules."""

    config_entry: HidrateConfigEntry

    def __init__(self, hass: HomeAssistant, entry: HidrateConfigEntry) -> None:
        self.mode: str = entry.data[CONF_MODE]
        opts = entry.options
        self.options_snapshot: dict[str, Any] = dict(opts)
        self.ble_interval = timedelta(
            minutes=opts.get(CONF_BLE_INTERVAL, DEFAULT_BLE_INTERVAL)
        )
        self.cloud_interval = timedelta(
            minutes=opts.get(CONF_CLOUD_INTERVAL, DEFAULT_CLOUD_INTERVAL)
        )
        intervals = []
        if self.has_bottle:
            intervals.append(self.ble_interval)
        if self.has_cloud:
            intervals.append(self.cloud_interval)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=min(intervals),
        )
        self.bottle_ml: float = float(opts.get(CONF_BOTTLE_ML, DEFAULT_BOTTLE_ML))
        self.upload_enabled: bool = (
            self.has_cloud and self.has_bottle and opts.get(CONF_UPLOAD, True)
        )
        self.push_totals: bool = opts.get(CONF_PUSH_TOTALS, True)

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.ledger = Ledger()
        self.local_goal_ml: float = DEFAULT_GOAL_ML
        self.glow_colour: str | None = None
        self.raw_frames: list[dict[str, Any]] = []
        self.bottle_info: BottleInfo | None = None
        self.bottle_meta: dict[str, Any] = {}
        self.bottle_status = BottleStatus()
        self.last_marks: tuple[int, int] | None = None
        self.last_left_ml: float | None = None
        self.cloud_snapshot: CloudSnapshot | None = None

        self._ble_lock = asyncio.Lock()
        self._ble_last_attempt: datetime | None = None
        self._ble_last_ok: datetime | None = None
        self._cloud_last_ok: datetime | None = None
        self._cloud_last_attempt: datetime | None = None
        self._force_ble = False
        self._force_cloud = False
        self.bottle_error: str | None = None
        self.cloud_error: str | None = None

        self.cloud: HidrateCloud | None = None
        if self.has_cloud:
            self.cloud = HidrateCloud(
                async_get_clientsession(hass),
                entry.data[CONF_USERNAME],
                entry.data[CONF_PASSWORD],
                installation_id=entry.data.get(CONF_INSTALLATION_ID),
                session_token=entry.data.get(CONF_SESSION_TOKEN),
                user_id=entry.data.get(CONF_USER_ID),
            )

    # -- mode ---------------------------------------------------------------

    @property
    def has_bottle(self) -> bool:
        return self.mode in (MODE_BLUETOOTH, MODE_HYBRID)

    @property
    def has_cloud(self) -> bool:
        return self.mode in (MODE_CLOUD, MODE_HYBRID)

    @property
    def address(self) -> str | None:
        return self.config_entry.data.get(CONF_ADDRESS)

    # -- storage ------------------------------------------------------------

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.ledger = Ledger.from_dict(data.get("ledger"))
        self.local_goal_ml = float(data.get("goal_ml", DEFAULT_GOAL_ML))
        self.glow_colour = data.get("glow_colour")
        self.raw_frames = data.get("raw_frames", [])
        self.bottle_meta = data.get("bottle", {})
        marks = data.get("last_marks")
        self.last_marks = tuple(marks) if marks else None  # type: ignore[assignment]
        self.last_left_ml = data.get("last_left_ml")
        for key, attr in (
            ("ble_last_ok", "_ble_last_ok"),
            ("cloud_last_ok", "_cloud_last_ok"),
        ):
            if data.get(key):
                setattr(self, attr, dt_util.parse_datetime(data[key]))

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "ledger": self.ledger.to_dict(),
                "goal_ml": self.local_goal_ml,
                "glow_colour": self.glow_colour,
                "raw_frames": self.raw_frames[-MAX_RAW_FRAMES:],
                "bottle": self.bottle_meta,
                "last_marks": list(self.last_marks) if self.last_marks else None,
                "last_left_ml": self.last_left_ml,
                "ble_last_ok": self._ble_last_ok.isoformat()
                if self._ble_last_ok
                else None,
                "cloud_last_ok": self._cloud_last_ok.isoformat()
                if self._cloud_last_ok
                else None,
            }
        )

    @callback
    def async_start_midnight_listener(self) -> Callable[[], None]:
        """Roll "today" over at local midnight instead of at the next sync."""

        @callback
        def _midnight(_now: datetime) -> None:
            self.async_set_updated_data(self._build())

        return async_track_time_change(self.hass, _midnight, hour=0, minute=0, second=5)

    @callback
    def _update_device(self) -> None:
        """Show firmware/serial on the device page once the bottle has been read."""
        registry = dr.async_get(self.hass)
        entry = self.config_entry
        device = registry.async_get_device(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)}
        )
        if device is None:
            return
        meta = self.bottle_meta
        changes = {
            "sw_version": meta.get("firmware"),
            "serial_number": meta.get("serial"),
            "model": meta.get("model"),
        }
        changes = {k: v for k, v in changes.items() if v and getattr(device, k) != v}
        if changes:
            registry.async_update_device(device.id, **changes)

    # -- Bluetooth presence -------------------------------------------------

    @callback
    def async_start_advert_listener(self) -> Callable[[], None]:
        """Sync soon after the bottle comes into range, instead of waiting for the timer."""
        if not self.has_bottle:
            return lambda: None

        @callback
        def _seen(
            info: bluetooth.BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
        ) -> None:
            if not self._is_our_bottle(info):
                return
            if info.address != self.address:
                self._remember_address(info.address)
            now = dt_util.utcnow()
            if self._ble_lock.locked():
                return
            if (
                self._ble_last_attempt
                and (now - self._ble_last_attempt).total_seconds()
                < ADVERT_RETRY_SECONDS
            ):
                return
            if self._ble_last_ok and now - self._ble_last_ok < self.ble_interval:
                return
            self._force_ble = True
            self.hass.async_create_task(self.async_request_refresh())

        return bluetooth.async_register_callback(
            self.hass,
            _seen,
            bluetooth.BluetoothCallbackMatcher(
                service_uuid=p.SERVICE_REF, connectable=True
            ),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )

    def _is_our_bottle(self, info: bluetooth.BluetoothServiceInfoBleak) -> bool:
        if info.address == self.address:
            return True
        wanted = normalise_name(self.config_entry.data.get(CONF_LOCAL_NAME))
        return bool(wanted) and normalise_name(info.name) == wanted

    @callback
    def _remember_address(self, address: str) -> None:
        """The bottle can show up under a new address; follow it by name."""
        _LOGGER.info("HidrateSpark bottle now seen at %s", address)
        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**self.config_entry.data, CONF_ADDRESS: address}
        )

    def _find_device(self):
        if self.address:
            device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if device:
                return device
        for info in bluetooth.async_discovered_service_info(
            self.hass, connectable=True
        ):
            if self._is_our_bottle(info):
                if info.address != self.address:
                    self._remember_address(info.address)
                return info.device
        return None

    # -- updates ------------------------------------------------------------

    def _due(self, last: datetime | None, interval: timedelta, now: datetime) -> bool:
        return last is None or now - last >= interval - timedelta(seconds=30)

    async def _async_update_data(self) -> HidrateData:
        now = dt_util.utcnow()
        if self.has_cloud and (
            self._force_cloud
            or self._due(self._cloud_last_attempt, self.cloud_interval, now)
        ):
            self._force_cloud = False
            await self._async_sync_cloud()
        if self.has_bottle and (
            self._force_ble or self._due(self._ble_last_attempt, self.ble_interval, now)
        ):
            self._force_ble = False
            await self._async_sync_bottle()
        if self.upload_enabled and self.ledger.pending_uploads():
            await self._async_upload_pending()
        return self._build()

    async def async_sync_now(self) -> None:
        self._force_ble = self.has_bottle
        self._force_cloud = self.has_cloud
        await self.async_refresh()

    # -- cloud --------------------------------------------------------------

    async def _async_sync_cloud(self) -> None:
        assert self.cloud is not None
        self._cloud_last_attempt = dt_util.utcnow()
        local_now = dt_util.now()
        start_yesterday = dt_util.start_of_local_day(local_now - timedelta(days=1))
        try:
            snapshot = await self.cloud.async_fetch(
                start_yesterday, local_now.date().isoformat()
            )
        except CloudAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CloudError as err:
            self.cloud_error = str(err)
            _LOGGER.warning("HidrateSpark cloud: %s", err)
            return
        self._remember_cloud_session()
        self.cloud_snapshot = snapshot
        added = self.ledger.merge_cloud_sips(snapshot.sips)
        self.cloud_error = None
        self._cloud_last_ok = dt_util.utcnow()
        if added:
            _LOGGER.debug("Merged %s new sip(s) from the cloud", added)
        await self._async_save()

    @callback
    def _remember_cloud_session(self) -> None:
        assert self.cloud is not None
        data = self.config_entry.data
        if (
            data.get(CONF_SESSION_TOKEN) != self.cloud.session_token
            or data.get(CONF_USER_ID) != self.cloud.user_id
            or data.get(CONF_INSTALLATION_ID) != self.cloud.installation_id
        ):
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={
                    **data,
                    CONF_SESSION_TOKEN: self.cloud.session_token,
                    CONF_USER_ID: self.cloud.user_id,
                    CONF_INSTALLATION_ID: self.cloud.installation_id,
                },
            )

    async def _async_upload_pending(self) -> None:
        assert self.cloud is not None
        tz = dt_util.get_default_time_zone()
        for sip in self.ledger.pending_uploads():
            try:
                if sip.upload == UPLOAD_ATTEMPTED:
                    # The last POST may have landed: look before posting again.
                    found = await self.cloud.async_find_sip(sip.client_id)
                    if found:
                        sip.cloud_id, sip.upload, sip.upload_error = (
                            found,
                            UPLOAD_DONE,
                            None,
                        )
                        continue
                sip.upload = UPLOAD_ATTEMPTED
                sip.upload_attempts += 1
                await self._async_save()
                sip.cloud_id = await self.cloud.async_upload_sip(
                    client_id=sip.client_id,
                    when=sip.time,
                    local_date=sip.time.astimezone(tz).date().isoformat(),
                    amount_ml=sip.amount_ml,
                    serial=self.bottle_meta.get("serial"),
                    time_zone=str(tz),
                    marks=sip.identity,
                )
                sip.upload, sip.upload_error = UPLOAD_DONE, None
            except CloudAuthError as err:
                await self._async_save()
                raise ConfigEntryAuthFailed(str(err)) from err
            except CloudUncertainError as err:
                sip.upload_error = str(err)  # stays ATTEMPTED: reconcile next time
            except CloudError as err:
                sip.upload_error = str(err)
                if sip.upload_attempts >= MAX_UPLOAD_ATTEMPTS:
                    sip.upload = UPLOAD_FAILED
                break  # cloud is unhappy; try the rest later
            finally:
                if (
                    sip.upload == UPLOAD_ATTEMPTED
                    and sip.upload_attempts >= MAX_UPLOAD_ATTEMPTS
                ):
                    sip.upload = UPLOAD_FAILED
        await self._async_save()

    async def async_retry_failed_uploads(self) -> int:
        failed = self.ledger.failed_uploads()
        for sip in failed:
            sip.upload, sip.upload_attempts = UPLOAD_ATTEMPTED, 0
        await self._async_save()
        await self.async_refresh()
        return len(failed)

    # -- bottle -------------------------------------------------------------

    async def _async_with_bottle(
        self, work: Callable[[BottleSession], Awaitable[Any]]
    ) -> Any:
        device = self._find_device()
        if device is None:
            raise BottleError(
                "The bottle isn't in range of any Bluetooth adapter or proxy"
            )
        async with self._ble_lock:
            client = await connect(device, self.config_entry.title)
            try:
                session = BottleSession(client)
                info = await session.read_info()
                self.bottle_info = info
                self.bottle_meta.update(
                    firmware=info.firmware.raw,
                    serial=info.serial,
                    model=info.model,
                    family=info.firmware.family.value,
                )
                return await work(session)
            finally:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001 - disconnect must never mask the real error
                    pass

    async def _async_sync_bottle(self) -> None:
        self._ble_last_attempt = dt_util.utcnow()
        try:
            await self._async_with_bottle(self._sync_session)
        except (BottleError, BleakError, TimeoutError, OSError) as err:
            self.bottle_error = str(err)
            _LOGGER.debug("HidrateSpark bottle sync: %s", err)
            return
        self.bottle_error = None
        self._ble_last_ok = dt_util.utcnow()
        self._update_device()
        await self._async_save()

    async def _sync_session(self, session: BottleSession) -> None:
        await session.drain(self._async_on_record)
        self.bottle_status = await session.read_status()
        if self.push_totals:
            data = self._build()
            try:
                await session.push_totals(data.today_ml, data.goal_ml, self.bottle_ml)
            except BottleError as err:
                _LOGGER.debug("Could not push totals to the bottle: %s", err)

    async def _async_on_record(self, received: ReceivedFrame) -> None:
        """Save one drained sip. Awaited before the bottle is told to forget it."""
        frame = received.frame
        when = received.sip_time
        self.raw_frames.append({"t": when.isoformat(), "hex": frame.raw.hex()})
        if frame.marks_usable:
            self.last_marks = (frame.low, frame.high)  # type: ignore[assignment]
        if (left := frame.left_ml(self.bottle_ml)) is not None:
            self.last_left_ml = round(left, 1)
        amount = frame.amount_ml(self.bottle_ml)
        if amount >= 1.0 and not frame.is_refill():
            raw_hex = frame.raw.hex()
            sip = Sip(
                client_id=make_client_id(
                    self.bottle_meta.get("serial"), when, frame.identity, raw_hex
                ),
                time=when,
                amount_ml=round(amount, 1),
                source=SOURCE_BOTTLE,
                left_ml=self.last_left_ml,
                raw_hex=raw_hex,
                identity=frame.identity,
                upload=UPLOAD_PENDING if self.upload_enabled else UPLOAD_NONE,
            )
            if self.ledger.add_bottle_sip(sip):
                _LOGGER.debug("Sip of %.1f mL at %s", sip.amount_ml, when)
        await self._async_save()

    async def async_bottle_command(
        self, work: Callable[[BottleSession], Awaitable[Any]]
    ) -> Any:
        """Run a one-off command (glow, calibrate, colour) on its own connection."""
        if not self.has_bottle:
            raise HomeAssistantError("This entry has no bottle")
        try:
            return await self._async_with_bottle(work)
        except (BottleError, BleakError, TimeoutError, OSError) as err:
            raise HomeAssistantError(str(err)) from err

    async def async_set_goal(self, goal_ml: float) -> None:
        self.local_goal_ml = goal_ml
        await self._async_save()
        self.async_set_updated_data(self._build())

    async def async_set_colour(self, name: str) -> None:
        await self.async_bottle_command(lambda s: s.set_colour(name))
        self.glow_colour = name
        await self._async_save()
        self.async_set_updated_data(self._build())

    # -- view ---------------------------------------------------------------

    def _left_ml(self) -> float | None:
        weight = self.bottle_status.weight
        if weight is not None and self.last_marks:
            low, high = self.last_marks
            left = p.weight_left_ml(weight, low, high, self.bottle_ml)
            if left is not None:
                return round(left, 1)
        return self.last_left_ml

    def _build(self) -> HidrateData:
        tz = dt_util.get_default_time_zone()
        today = dt_util.now().date()
        sips_today = self.ledger.for_day(today, tz)

        goal, source = self.local_goal_ml, "local"
        snap = self.cloud_snapshot
        cloud_goal = None
        if snap:
            cloud_goal = (snap.day.goal_ml if snap.day else None) or snap.user_goal_ml
        if cloud_goal:
            goal, source = cloud_goal, "cloud"

        charge = self.bottle_status.charge
        return HidrateData(
            today_ml=self.ledger.total_for_day(today, tz),
            goal_ml=goal,
            goal_source=source,
            sips_today=len(sips_today),
            last_sip=self.ledger.last_sip(),
            left_ml=self._left_ml() if self.has_bottle else None,
            battery=self.bottle_status.battery,
            charging=charge.charging or charge.charged if charge else None,
            needs_calibration=charge.needs_calibration if charge else None,
            cloud_total_ml=snap.day.total_ml
            if snap and snap.day and snap.day.date == today.isoformat()
            else None,
            pending_uploads=len(self.ledger.pending_uploads()),
            failed_uploads=len(self.ledger.failed_uploads()),
            bottle_last_sync=self._ble_last_ok,
            cloud_last_sync=self._cloud_last_ok,
            bottle_error=self.bottle_error,
            cloud_error=self.cloud_error,
        )
