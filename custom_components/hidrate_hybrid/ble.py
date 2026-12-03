"""One Bluetooth connection to a HidrateSpark bottle.

Home Assistant independent apart from bleak, so a session can be driven by a
fake client in tests. All byte-level decisions live in :mod:`.protocol`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

from . import protocol as p

_LOGGER = logging.getLogger(__name__)

READ_TIMEOUT = 10.0  # bleak puts no deadline on a read
WRITE_SPACING = 0.05  # the bottle drops writes sent back to back
FIRST_FRAME_TIMEOUT = 10.0
IDLE_TIMEOUT = 4.0
MAX_REREQUESTS = 5
DRAIN_LIMIT = 180.0
REPEAT_LIMIT = 3  # the same record this many times means the bottle is stuck


class BottleError(Exception):
    """The bottle could not be reached or refused something."""


@dataclass
class BottleInfo:
    firmware: p.Firmware
    serial: str | None = None
    model: str | None = None
    characteristics: set[str] = field(default_factory=set)


@dataclass
class BottleStatus:
    battery: int | None = None
    charge: p.ChargeState | None = None
    weight: int | None = None


@dataclass
class ReceivedFrame:
    frame: p.SipFrame
    received_at: datetime

    @property
    def sip_time(self) -> datetime:
        return self.received_at - timedelta(seconds=max(0, self.frame.seconds_ago or 0))


class BottleSession:
    """Wraps a connected bleak client with the bottle's rules."""

    def __init__(self, client: BleakClient) -> None:
        self._client = client
        self._last_write = 0.0
        self.info: BottleInfo | None = None

    # -- primitives -------------------------------------------------------

    async def _read(self, uuid: str) -> bytes | None:
        if self.info and uuid not in self.info.characteristics:
            return None
        try:
            return bytes(
                await asyncio.wait_for(self._client.read_gatt_char(uuid), READ_TIMEOUT)
            )
        except (TimeoutError, BleakError, OSError) as err:
            _LOGGER.debug("Read of %s failed: %s", uuid, err)
            return None

    async def write(self, uuid: str, data: bytes) -> None:
        """The only way bytes reach the bottle."""
        uuid = uuid.lower()
        if uuid in p.NEVER_WRITE or uuid not in p.WRITABLE:
            raise BottleError(f"Refusing to write to {uuid}")
        if self.info and uuid not in self.info.characteristics:
            raise BottleError(f"This bottle has no characteristic {uuid}")
        wait = WRITE_SPACING - (time.monotonic() - self._last_write)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            await self._client.write_gatt_char(uuid, data, response=True)
        except (TimeoutError, BleakError, OSError) as err:
            raise BottleError(f"Write failed: {err}") from err
        finally:
            self._last_write = time.monotonic()

    # -- reads ------------------------------------------------------------

    async def read_info(self) -> BottleInfo:
        chars: set[str] = set()
        for service in self._client.services:
            for char in service.characteristics:
                chars.add(char.uuid.lower())
        self.info = BottleInfo(firmware=p.Firmware.parse(None), characteristics=chars)
        self.info.firmware = p.Firmware.parse(await self._read(p.FIRMWARE_REVISION))
        self.info.serial = p.parse_text(await self._read(p.SERIAL_NUMBER))
        self.info.model = p.parse_text(await self._read(p.MODEL_NUMBER))
        return self.info

    async def read_status(self) -> BottleStatus:
        status = BottleStatus()
        if (raw := await self._read(p.BATTERY_LEVEL)) is not None:
            status.battery = p.parse_battery(raw)
        if (raw := await self._read(p.COMMANDS)) is not None:
            status.charge = p.parse_commands_state(raw)
        # Refused on some firmware (90.x); that's fine.
        if (raw := await self._read(p.WEIGHT)) is not None:
            status.weight = p.parse_weight(raw)
        return status

    # -- the sip drain ----------------------------------------------------

    async def drain(
        self, on_record: Callable[[ReceivedFrame], Awaitable[None]]
    ) -> list[ReceivedFrame]:
        """Ask the bottle for its stored sips and hand each one to ``on_record``.

        ``on_record`` is awaited *before* an acknowledgement is sent, so a sip
        is saved before the bottle is told it may forget it.
        """
        assert self.info is not None
        fw = self.info.firmware
        if not fw.can_read_sips:
            raise BottleError(f"Firmware {fw.raw!r} is not supported for reading sips")
        char = p.choose_sip_characteristic(self.info.characteristics)
        if char is None:
            raise BottleError("This bottle exposes no known sip characteristic")

        queue: asyncio.Queue[tuple[bytes, datetime]] = asyncio.Queue()

        def _notify(_: object, data: bytearray) -> None:
            queue.put_nowait((bytes(data), datetime.now(UTC)))

        try:
            await self._client.start_notify(char, _notify)
        except (TimeoutError, BleakError, OSError) as err:
            raise BottleError(f"Could not subscribe to sips: {err}") from err
        records: list[ReceivedFrame] = []
        repeats: dict[tuple[int, int, int, int], int] = {}
        history = bytes([fw.history_byte])
        try:
            await self.write(char, history)
            deadline = time.monotonic() + DRAIN_LIMIT
            timeout = FIRST_FRAME_TIMEOUT
            rerequests = 0
            last_remaining = 0
            while time.monotonic() < deadline:
                try:
                    data, received = await asyncio.wait_for(queue.get(), timeout)
                except TimeoutError:
                    if last_remaining > 0 and rerequests < MAX_REREQUESTS:
                        rerequests += 1
                        await self.write(char, history)
                        continue
                    break
                timeout = IDLE_TIMEOUT
                frame = p.parse_sip_frame(data)
                last_remaining = frame.remaining
                _LOGGER.debug(
                    "Sip frame %s (remaining %s)", data.hex(), frame.remaining
                )

                if not frame.has_record:
                    if frame.remaining > 0 and rerequests < MAX_REREQUESTS:
                        rerequests += 1
                        await self.write(char, history)
                        continue
                    break
                rerequests = 0

                if (key := frame.identity) is not None:
                    repeats[key] = repeats.get(key, 0) + 1
                    if repeats[key] > REPEAT_LIMIT:
                        _LOGGER.warning(
                            "Bottle keeps resending the same record; stopping"
                        )
                        break

                received_frame = ReceivedFrame(frame, received)
                await on_record(received_frame)
                records.append(received_frame)

                if fw.needs_ack:
                    await self.write(char, bytes([p.ACK]))
                if frame.remaining == 0:
                    break
                if fw.needs_ack:
                    await self.write(char, history)
                # Modern bottles stream the rest on their own; if they stall,
                # the idle timeout above asks again.
        finally:
            try:
                await self._client.stop_notify(char)
            except (BleakError, OSError):
                pass
        return records

    # -- controls ---------------------------------------------------------

    async def glow(self, style: str = "flash") -> None:
        await self.write(p.GLOW_NOW, p.cmd_glow(style))

    async def calibrate(self, which: str) -> None:
        assert self.info is not None
        fw = self.info.firmware
        if not fw.can_calibrate:
            raise BottleError(f"Firmware {fw.raw!r} can't be calibrated from here")
        byte = fw.calibrate_empty_byte if which == "empty" else p.CALIBRATE_FULL
        await self.write(p.COMMANDS, bytes([byte]))

    async def set_colour(self, name: str) -> None:
        assert self.info is not None
        target = self.info.firmware.colour_target
        if target is None:
            raise BottleError("This bottle's firmware has no colour setting")
        if target == p.SETTINGS:
            current = await self._read(p.SETTINGS)
            if current is None:
                raise BottleError("Could not read the bottle's settings")
            data = p.steel_settings_with_colour(current, name)
        else:
            data = p.colour_bytes(name)
        await self.write(target, data)
        check = await self._read(target)
        if check is not None and check[-4:] != data[-4:]:
            raise BottleError("The bottle did not keep the colour")

    async def write_many(self, writes: list[tuple[str, bytes]]) -> int:
        """Send several writes in order, skipping characteristics this bottle lacks."""
        assert self.info is not None
        sent = 0
        for target, data in writes:
            if target in self.info.characteristics:
                await self.write(target, data)
                sent += 1
        return sent


async def connect(
    ble_device: BLEDevice,
    name: str,
    disconnected: Callable[[BleakClient], None] | None = None,
) -> BleakClient:
    """Connect through Home Assistant's Bluetooth stack (adapters or ESPHome proxies)."""
    from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

    try:
        return await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            name,
            disconnected_callback=disconnected,
            max_attempts=3,
        )
    except (TimeoutError, BleakError, OSError) as err:
        raise BottleError(f"Could not connect: {err}") from err
