"""Keeps one bottle (Bluetooth), one account (cloud), or both, in step."""

from __future__ import annotations

import asyncio
import logging
import uuid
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
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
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
    CONF_BED_TIME,
    CONF_BLE_INTERVAL,
    CONF_BOTTLE_ML,
    CONF_CLOUD_INTERVAL,
    CONF_GOAL_GLOW,
    CONF_INSTALLATION_ID,
    CONF_LOCAL_NAME,
    CONF_MODE,
    CONF_PUSH_TOTALS,
    CONF_REMINDER_ALWAYS,
    CONF_REMINDER_INTERVAL,
    CONF_REMINDER_STYLE,
    CONF_REMINDERS,
    CONF_SESSION_TOKEN,
    CONF_UPLOAD,
    CONF_USER_ID,
    CONF_WAKE_TIME,
    DEFAULT_BED_TIME,
    DEFAULT_BLE_INTERVAL,
    DEFAULT_BOTTLE_ML,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_GOAL_ML,
    DEFAULT_PUSH_TOTALS,
    DEFAULT_REMINDER_INTERVAL,
    DEFAULT_REMINDER_STYLE,
    DEFAULT_WAKE_TIME,
    DOMAIN,
    EVENT_SIP,
    MAX_RAW_FRAMES,
    MAX_UPLOAD_ATTEMPTS,
    MODE_BLUETOOTH,
    MODE_CLOUD,
    MODE_HYBRID,
    PACE_MARGIN,
    STORAGE_VERSION,
)
from .history import DailyHistory
from .ledger import (
    SOURCE_BOTTLE,
    SOURCE_MANUAL,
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
    yesterday_ml: float | None = None
    average_7d_ml: float | None = None
    streak: int = 0
    best_streak: int = 0
    expected_ml: float | None = None
    sip_glow: bool | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def behind(self) -> bool | None:
        if self.expected_ml is None:
            return None
        return self.today_ml < self.expected_ml - self.goal_ml * PACE_MARGIN

    @property
    def progress(self) -> float | None:
        if not self.goal_ml:
            return None
        return round(min(999.0, self.today_ml / self.goal_ml * 100), 1)


def time_to_seconds(value: str) -> int:
    parts = [int(x) for x in str(value).split(":")]
    parts += [0] * (3 - len(parts))
    return (parts[0] * 3600 + parts[1] * 60 + parts[2]) % p.SECONDS_IN_DAY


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
        # Upload bottle sips and drinks logged in HA to the cloud.
        self.upload_enabled: bool = self.has_cloud and opts.get(CONF_UPLOAD, True)
        self.push_totals: bool = opts.get(CONF_PUSH_TOTALS, DEFAULT_PUSH_TOTALS)
        self.reminders: bool = self.has_bottle and opts.get(CONF_REMINDERS, False)
        self.wake_s = time_to_seconds(opts.get(CONF_WAKE_TIME, DEFAULT_WAKE_TIME))
        self.bed_s = time_to_seconds(opts.get(CONF_BED_TIME, DEFAULT_BED_TIME))
        self.reminder_interval = int(
            opts.get(CONF_REMINDER_INTERVAL, DEFAULT_REMINDER_INTERVAL)
        )
        self.reminder_style: str = opts.get(CONF_REMINDER_STYLE, DEFAULT_REMINDER_STYLE)
        self.reminder_always: bool = opts.get(CONF_REMINDER_ALWAYS, False)
        self.goal_glow: bool = opts.get(CONF_GOAL_GLOW, True)

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.ledger = Ledger()
        self.local_goal_ml: float = DEFAULT_GOAL_ML
        # True once the user sets Local daily goal; until then it's a placeholder.
        self.goal_set = False
        self.glow_colour: str | None = None
        self.raw_frames: list[dict[str, Any]] = []
        self.bottle_info: BottleInfo | None = None
        self.bottle_meta: dict[str, Any] = {}
        self.bottle_status = BottleStatus()
        self.last_marks: tuple[int, int] | None = None
        self.last_left_ml: float | None = None
        self.cloud_snapshot: CloudSnapshot | None = None
        self.history = DailyHistory()
        self.sip_glow: bool | None = None  # None: never written, leave the bottle alone
        self.rows_written: str | None = None  # what the bottle's reminder rows hold
        self.rows_date: str | None = None
        self.cloud_seen = False  # first cloud sync doesn't fire sip events

        self._ble_lock = asyncio.Lock()
        self._ble_last_attempt: datetime | None = None
        self._ble_last_ok: datetime | None = None
        self._cloud_last_ok: datetime | None = None
        self._cloud_last_attempt: datetime | None = None
        self._force_ble = False
        self._force_cloud = False
        self.bottle_error: str | None = None
        self.cloud_error: str | None = None
        # Hybrid only: the cloud refused the password. The bottle keeps syncing
        # while the user re-enters it; the reload after reauth clears this.
        self.cloud_auth_lost = False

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
        # Before 0.4.0 the placeholder was saved too: only a changed value was set.
        self.goal_set = bool(
            data.get("goal_set", self.local_goal_ml != DEFAULT_GOAL_ML)
        )
        self.glow_colour = data.get("glow_colour")
        self.raw_frames = data.get("raw_frames", [])[-MAX_RAW_FRAMES:]
        self.bottle_meta = data.get("bottle", {})
        marks = data.get("last_marks")
        self.last_marks = tuple(marks) if marks else None  # type: ignore[assignment]
        self.last_left_ml = data.get("last_left_ml")
        self.history = DailyHistory.from_dict(data.get("history"))
        self.sip_glow = data.get("sip_glow")
        self.rows_written = data.get("rows_written")
        self.rows_date = data.get("rows_date")
        self.cloud_seen = data.get("cloud_seen", False)
        self._backfill_history()
        self._backfill_uploads()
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
                "goal_set": self.goal_set,
                "glow_colour": self.glow_colour,
                "raw_frames": self.raw_frames[-MAX_RAW_FRAMES:],
                "bottle": self.bottle_meta,
                "last_marks": list(self.last_marks) if self.last_marks else None,
                "last_left_ml": self.last_left_ml,
                "history": self.history.to_dict(),
                "sip_glow": self.sip_glow,
                "rows_written": self.rows_written,
                "rows_date": self.rows_date,
                "cloud_seen": self.cloud_seen,
                "ble_last_ok": self._ble_last_ok.isoformat()
                if self._ble_last_ok
                else None,
                "cloud_last_ok": self._cloud_last_ok.isoformat()
                if self._cloud_last_ok
                else None,
            }
        )

    def _backfill_history(self) -> None:
        """Fill per-day totals from sips already in the ledger (e.g. after an upgrade)."""
        tz = dt_util.get_default_time_zone()
        for day in {s.time.astimezone(tz).date() for s in self.ledger.sips}:
            if self.history.total(day) is None:
                self.history.record(
                    day, self.ledger.total_for_day(day, tz), self.local_goal_ml
                )

    def _backfill_uploads(self) -> None:
        """Turning uploads on later also sends the last 30 days of local sips."""
        if not self.upload_enabled:
            return
        cutoff = dt_util.utcnow() - timedelta(days=30)
        for sip in self.ledger.sips:
            if (
                sip.source in (SOURCE_BOTTLE, SOURCE_MANUAL)
                and sip.upload == UPLOAD_NONE
                and not sip.cloud_id
                and sip.time >= cutoff
            ):
                sip.upload = UPLOAD_PENDING

    def _rerecord(self, sips: list[Sip]) -> None:
        """Late sips (drained after midnight, synced late by the app) change past days."""
        tz = dt_util.get_default_time_zone()
        for day in {s.time.astimezone(tz).date() for s in sips}:
            entry = self.history.days.get(day.isoformat())
            goal = entry["goal"] if entry else self.local_goal_ml
            self.history.record(day, self.ledger.total_for_day(day, tz), goal)

    @callback
    def _fire_sip(self, sip: Sip) -> None:
        """An event per new drink, for automations (and the logbook)."""
        tz = dt_util.get_default_time_zone()
        today = dt_util.now().date()
        device = dr.async_get(self.hass).async_get_device(
            identifiers={
                (DOMAIN, self.config_entry.unique_id or self.config_entry.entry_id)
            }
        )
        self.hass.bus.async_fire(
            EVENT_SIP,
            {
                "config_entry_id": self.config_entry.entry_id,
                "device_id": device.id if device else None,
                "name": self.config_entry.title,
                "amount_ml": sip.amount_ml,
                "time": sip.time.isoformat(),
                "source": sip.source,
                "today_ml": self.ledger.total_for_day(today, tz),
            },
        )

    async def async_log_drink(
        self, amount_ml: float, when: datetime | None = None
    ) -> Sip:
        """Record a drink that didn't come from the bottle (a glass, a coffee...)."""
        when = dt_util.as_utc(when) if when else dt_util.utcnow()
        sip = Sip(
            client_id=f"ha-manual-{uuid.uuid4().hex[:20]}",
            time=when,
            amount_ml=round(float(amount_ml), 1),
            source=SOURCE_MANUAL,
            upload=UPLOAD_PENDING if self.upload_enabled else UPLOAD_NONE,
        )
        self.ledger.add_manual(sip)
        self._rerecord([sip])
        await self._async_save()
        self._fire_sip(sip)
        if self.upload_enabled and not self.cloud_auth_lost:
            try:
                await self._async_upload_pending()
            except ConfigEntryAuthFailed as err:
                self._lose_cloud_auth(err)
        self._refresh_view()
        return sip

    @callback
    def _refresh_view(self) -> None:
        """Recompute what entities show without resetting the sync timer."""
        self.data = self._build()
        self.async_update_listeners()

    @callback
    def async_start_midnight_listener(self) -> Callable[[], None]:
        """Roll "today" over at local midnight, and keep "behind pace" current."""

        @callback
        def _tick(_now: datetime) -> None:
            if self.data is not None:
                self._refresh_view()

        unsub_midnight = async_track_time_change(
            self.hass, _tick, hour=0, minute=0, second=5
        )
        unsub_interval = async_track_time_interval(
            self.hass, _tick, timedelta(minutes=5)
        )

        def _unsub() -> None:
            unsub_midnight()
            unsub_interval()

        return _unsub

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
        if (
            self.has_cloud
            and not self.cloud_auth_lost
            and (
                self._force_cloud
                or self._due(self._cloud_last_attempt, self.cloud_interval, now)
            )
        ):
            self._force_cloud = False
            try:
                await self._async_sync_cloud()
            except ConfigEntryAuthFailed as err:
                self._lose_cloud_auth(err)
        if self.has_bottle and (
            self._force_ble or self._due(self._ble_last_attempt, self.ble_interval, now)
        ):
            self._force_ble = False
            await self._async_sync_bottle()
        if (
            self.upload_enabled
            and not self.cloud_auth_lost
            and self.ledger.pending_uploads()
        ):
            try:
                await self._async_upload_pending()
            except ConfigEntryAuthFailed as err:
                self._lose_cloud_auth(err)
        return self._build()

    @callback
    def _lose_cloud_auth(self, err: ConfigEntryAuthFailed) -> None:
        """The cloud refused the password.

        Cloud only: fail the update, so Home Assistant asks for the password.
        Hybrid: ask for it too, but keep syncing the bottle in the meantime.
        """
        if not self.has_bottle:
            raise err
        _LOGGER.warning("HidrateSpark cloud refused the login: %s", err)
        self.cloud_auth_lost = True
        self.cloud_error = str(err)
        self.config_entry.async_start_reauth(self.hass)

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
        removed = self.ledger.remove_deleted_in_cloud(
            {s["id"] for s in snapshot.sips}, start_yesterday
        )
        self.cloud_error = None
        self._cloud_last_ok = dt_util.utcnow()
        if added or removed:
            _LOGGER.debug(
                "Cloud: %s new sip(s), %s deleted in the app", len(added), len(removed)
            )
        self._rerecord(added + removed)
        if self.cloud_seen:
            for sip in added:
                self._fire_sip(sip)
        self.cloud_seen = True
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

    def reminder_plan(self, goal_ml: float) -> p.ReminderPlan | None:
        if not self.reminders:
            return None
        return p.ReminderPlan(
            goal_ml=goal_ml,
            wake_s=self.wake_s,
            bed_s=self.bed_s,
            interval_min=self.reminder_interval,
            style=self.reminder_style,
            always=self.reminder_always,
            goal_glow=self.goal_glow,
        )

    async def _sync_session(self, session: BottleSession) -> None:
        await session.drain(self._async_on_record)
        self.bottle_status = await session.read_status()
        try:
            await self._write_settings(session)
        except BottleError as err:
            _LOGGER.debug("Could not update the bottle's settings: %s", err)

    def known_goal(self, data: HidrateData) -> float | None:
        """The goal, if it came from the cloud or the user set it; never the placeholder."""
        if data.goal_source == "cloud" or self.goal_set:
            return data.goal_ml
        return None

    async def _write_settings(self, session: BottleSession) -> None:
        """Today's total, goal, clock, reminder rows and sip glow, as needed.

        The bottle's own goal and total can't be read back, so nothing is written
        unless the user asked for it: totals only with the option on (or reminders,
        which need them), and the goal only once it is known.
        """
        assert session.info is not None
        data = self._build()
        goal = self.known_goal(data)
        # Reminder rows are spread over the goal: without a real one, don't remind.
        plan = self.reminder_plan(goal) if goal is not None else None
        push = self.push_totals or plan is not None
        today = dt_util.now().date().isoformat()
        rows_key = (
            repr((plan, session.info.firmware.raw, self.bottle_ml)) if plan else "off"
        )
        if plan is not None:
            # Older firmware stores "already passed today" in each row: refresh daily.
            write_rows = rows_key != self.rows_written or today != self.rows_date
        else:
            # Wipe once if we ever wrote reminders; otherwise leave the bottle's alone.
            write_rows = self.rows_written not in (None, "off")
        if not (push or write_rows or self.sip_glow is not None):
            return
        now = dt_util.now()
        writes = p.settings_writes(
            fw=session.info.firmware,
            bottle_ml=self.bottle_ml,
            today_ml=data.today_ml if push else None,
            goal_ml=goal if push else None,
            now_s=now.hour * 3600 + now.minute * 60 + now.second,
            plan=plan,
            write_rows=write_rows,
            sip_glow=self.sip_glow,
        )
        if writes:
            await session.write_many(writes)
        if write_rows:
            self.rows_written, self.rows_date = rows_key, today

    async def async_set_sip_glow(self, on: bool) -> None:
        await self.async_bottle_command(
            lambda s: s.write(p.COMMANDS, p.cmd_sip_glow(on))
        )
        self.sip_glow = on
        await self._async_save()
        self._refresh_view()

    async def _async_on_record(self, received: ReceivedFrame) -> None:
        """Save one drained sip. Awaited before the bottle is told to forget it."""
        frame = received.frame
        when = received.sip_time
        self.raw_frames.append({"t": when.isoformat(), "hex": frame.raw.hex()})
        del self.raw_frames[:-MAX_RAW_FRAMES]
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
                self._rerecord([sip])
                self._fire_sip(sip)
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
        self.goal_set = True
        await self._async_save()
        self._refresh_view()

    async def async_set_colour(self, name: str) -> None:
        await self.async_bottle_command(lambda s: s.set_colour(name))
        self.glow_colour = name
        await self._async_save()
        self._refresh_view()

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
        today_ml = self.ledger.total_for_day(today, tz)
        self.history.record(today, today_ml, goal)
        now = dt_util.now()
        now_s = now.hour * 3600 + now.minute * 60 + now.second
        return HidrateData(
            today_ml=today_ml,
            yesterday_ml=self.history.total(today - timedelta(days=1)),
            average_7d_ml=self.history.average(today),
            streak=self.history.streak(today),
            best_streak=self.history.best_streak(),
            expected_ml=round(
                p.expected_by_now(goal, self.wake_s, self.bed_s, now_s), 1
            ),
            sip_glow=self.sip_glow,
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
