"""HidrateSpark Bluetooth protocol: bytes in, facts out.

This module imports neither Home Assistant nor bleak, so every byte it reads
or writes is covered by unit tests without a bottle present.

The facts here were cross-checked between two independent community
reverse-engineering efforts (both MIT licensed) and re-implemented from scratch:

* tech2urdoor/ha-hidrate-spark  -- docs/protocol.md
* loryanstrant/HA-HidrateSpark-Bluetooth-Proxy -- docs/PROTOCOL.md

Where they disagree, the more conservative behaviour is used and the choice is
commented. See docs/PROTOCOL.md in this repository for the write-up.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from enum import StrEnum

# --- Discovery -------------------------------------------------------------

SERVICE_REF = "45855422-6565-4cd7-a2a9-fe8af41b85e8"
SERVICE_USER = "bf2d1ba0-c473-49f2-9571-0ce69036c642"
LOCAL_NAME_RE = re.compile(r"^h2o[0-9a-fA-F]{5}")

# --- Characteristics -------------------------------------------------------

FIRMWARE_REVISION = "00002a26-0000-1000-8000-00805f9b34fb"
SERIAL_NUMBER = "00002a25-0000-1000-8000-00805f9b34fb"
MODEL_NUMBER = "00002a24-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"

USER_DATA = "bf2d1ba1-c473-49f2-9571-0ce69036c642"  # sips, modern path
SIPS = "016e11b1-6c8a-4074-9e5a-076053f93784"  # sips, legacy path (and the one both docs confirm)
COMMANDS = "e3578b0d-caa7-46d6-b7c2-7331c08de044"  # totals, goal, calibrate; byte 1 = charge state
SCHEDULE = "b44b03f0-b850-4090-86eb-72863fb3618d"  # clock, reminder rows, goal glow
WEIGHT = "1807a063-4e2d-4636-981a-35e93d1c7b94"  # live level, u16 big-endian
GLOW_NOW = "a1d9a5bf-f5d8-49f3-a440-e6bf27440cb0"
GLOW_COLOUR = "b810e826-cf05-4b46-a725-07bc0fa2e5d9"  # Nordic firmware
SETTINGS = "31fb5b6c-0166-4c97-ba1d-bf0a82fbbcb6"  # Steel firmware: size + colours

# Writing any of these can wipe data or touch firmware. The BLE client refuses
# them before it even checks the connection.
CAPACITY = "316c4914-1f59-462e-af06-185418674c0c"
RUNNING_TOTAL = "6ac24e8b-056c-4077-8221-8f816ade71e6"
FIRMWARE_UPDATE = "00060001-f8ce-11e4-abf4-0002a5d5c51b"
FIRMWARE_UPDATE_SMP = "da2e7828-fbce-4e01-ae9e-261174997c48"
NEVER_WRITE = frozenset({CAPACITY, RUNNING_TOTAL, FIRMWARE_UPDATE, FIRMWARE_UPDATE_SMP})

# The only characteristics this integration will ever write to.
WRITABLE = frozenset(
    {SIPS, USER_DATA, COMMANDS, SCHEDULE, GLOW_NOW, GLOW_COLOUR, SETTINGS}
)

# --- Commands --------------------------------------------------------------

HISTORY_MODERN = 0x57
HISTORY_LEGACY = 0x55
ACK = 0x33
CALIBRATE_EMPTY_NEW = 0x40  # firmware major >= 50
CALIBRATE_EMPTY_OLD = 0xA0
CALIBRATE_FULL = 0x41
CMD_TODAY_TOTAL = 0x21
CMD_GOAL = 0x22
SIP_GLOW_ON = 0xB1
SIP_GLOW_OFF = 0xB0

REFERENCE_BOTTLE_ML = 592  # today's total is sent in hundredths of this
REFERENCE_BOTTLE_ML_OLD = 710  # ... or of this on firmware major <= 7

GLOW_STYLES: dict[str, int] = {
    "bright": 0xB4,
    "medium": 0xB0,
    "dim": 0xAC,
    "pulse": 0x00,
    "pulse_white": 0x01,
    "pulse_effect": 0x2C,
    "spin": 0x30,
    "flash": 0x34,
}

GLOW_COLOURS: dict[str, tuple[int, int]] = {
    "rainbow": (0x0001, 0x03BF),
    "blue": (0x077F, 0x03BF),
    "red": (0xFC08, 0xF800),
    "gold": (0xFE20, 0xFFA0),
    "lime": (0xB7EB, 0x2F8E),
    "aqua": (0x07FF, 0x07E1),
    "purple": (0x841F, 0xA81F),
    "white": (0xCE9B, 0xFFFF),
}

SIP_FRAME_LEN = 16
REFILL_THRESHOLD = 0.05  # a rise of 5% of the bottle counts as a refill
WEIGHT_MARK_MARGIN = 0.10


# --- Firmware --------------------------------------------------------------


class Family(StrEnum):
    """Hardware family, picked by the firmware's major version."""

    EARLIEST = "earliest"  # < 8: not supported
    OLDER_ACK = "older_ack"  # 8-19: waits for an ACK after each sip
    OTHER_PRODUCT = "other_product"  # 20-29: a different product
    OLDER = "older"  # 30-39
    CYPRESS = "cypress"  # 40-79 (50-59 = "Steel")
    NORDIC = "nordic"  # 80-99 ("PRO")
    TELINK = "telink"  # 100-110
    UNKNOWN = "unknown"  # >= 111 or unparsable


@dataclass(frozen=True)
class Firmware:
    """A parsed firmware revision string such as ``"53.63"``."""

    raw: str
    major: int | None
    minor: int | None

    @classmethod
    def parse(cls, raw: str | bytes | None) -> Firmware:
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).split(b"\x00", 1)[0].decode("ascii", "replace")
        raw = (raw or "").strip()
        match = re.match(r"^\s*(\d+)(?:\.(\d+))?", raw)
        if not match:
            return cls(raw, None, None)
        minor = int(match.group(2)) if match.group(2) is not None else None
        return cls(raw, int(match.group(1)), minor)

    @property
    def family(self) -> Family:
        m = self.major
        if m is None:
            return Family.UNKNOWN
        if m < 8:
            return Family.EARLIEST
        if m < 20:
            return Family.OLDER_ACK
        if m < 30:
            return Family.OTHER_PRODUCT
        if m < 40:
            return Family.OLDER
        if m < 80:
            return Family.CYPRESS
        if m < 100:
            return Family.NORDIC
        if m <= 110:
            return Family.TELINK
        return Family.UNKNOWN

    @property
    def is_steel(self) -> bool:
        return self.major is not None and 50 <= self.major <= 59

    @property
    def can_read_sips(self) -> bool:
        """Families we are willing to drain.

        Sips are one-shot: once read they are gone from the bottle. Both
        reference projects refuse the earliest bottles and the "other product"
        range. tech2urdoor also refuses Telink; loryanstrant attempts it. We
        attempt Telink and unknown-but-parsable versions too, but every frame is
        stored raw in the ledger so a wrong decode can be redone later.
        """
        return (
            self.family not in (Family.EARLIEST, Family.OTHER_PRODUCT)
            and self.major is not None
        )

    @property
    def history_byte(self) -> int:
        m, n = self.major, self.minor
        if m is None:
            return HISTORY_MODERN
        if m == 7 and n is not None and n >= 24:
            return HISTORY_MODERN
        if m < 30 or self.family is Family.TELINK:
            return HISTORY_LEGACY
        return HISTORY_MODERN

    @property
    def needs_ack(self) -> bool:
        """Older and Telink bottles hold the head record until acknowledged."""
        return self.major is not None and (
            self.major < 30 or self.family is Family.TELINK
        )

    @property
    def calibrate_empty_byte(self) -> int:
        return CALIBRATE_EMPTY_NEW if (self.major or 0) >= 50 else CALIBRATE_EMPTY_OLD

    @property
    def can_calibrate(self) -> bool:
        return (
            self.major is not None
            and self.major >= 8
            and self.family is not Family.TELINK
        )

    @property
    def colour_target(self) -> str | None:
        if self.is_steel:
            return SETTINGS
        if self.family is Family.NORDIC:
            return GLOW_COLOUR
        return None


# --- Sip frames ------------------------------------------------------------


@dataclass(frozen=True)
class SipFrame:
    """One notification from the sip characteristic."""

    remaining: int
    percent: int | None = None
    marker: int | None = None
    seconds_ago: int | None = None
    low: int | None = None
    high: int | None = None
    start: int | None = None
    stop: int | None = None
    raw: bytes = b""

    @property
    def has_record(self) -> bool:
        """False for a short "N pending" frame or an empty record."""
        if self.seconds_ago is None:
            return False
        empty = self.marker == 0 and self.seconds_ago == 0 and self.start == self.stop
        return not empty

    @property
    def marks_usable(self) -> bool:
        return (
            self.low is not None and self.high is not None and self.high > self.low >= 0
        )

    @property
    def levels_usable(self) -> bool:
        return self.marks_usable and bool(self.start or self.stop)

    @property
    def identity(self) -> tuple[int, int, int, int] | None:
        """A replayed record repeats these four values byte for byte."""
        if not self.levels_usable:
            return None
        return (self.low, self.high, self.start, self.stop)  # type: ignore[return-value]

    def share(self, level: int) -> float:
        """How full the bottle is at ``level``, 0..1, using the frame's own marks."""
        assert self.low is not None and self.high is not None
        span = self.high - self.low
        if span <= 0:
            return 0.0
        return min(1.0, max(0.0, (level - self.low) / span))

    def amount_ml(self, bottle_ml: float) -> float:
        """Millilitres drunk. Negative means the level rose (a refill)."""
        if self.levels_usable:
            return (self.share(self.start) - self.share(self.stop)) * bottle_ml  # type: ignore[arg-type]
        # Fallback for firmware that sends no marks: byte 1 is the sip as a
        # whole percent of the bottle (seen on older captures and on 90.11).
        if self.percent:
            return self.percent / 100 * bottle_ml
        return 0.0

    def left_ml(self, bottle_ml: float) -> float | None:
        """Water left in the bottle after this sip."""
        if not self.levels_usable:
            return None
        return self.share(self.stop) * bottle_ml  # type: ignore[arg-type]

    def is_refill(self) -> bool:
        if not self.levels_usable:
            return False
        return self.share(self.stop) - self.share(self.start) >= REFILL_THRESHOLD  # type: ignore[arg-type]


def parse_sip_frame(data: bytes | bytearray) -> SipFrame:
    """Decode one sip notification.

    Layout (little-endian, 16 bytes; firmware 90.x pads to 20)::

        0   u8   records still waiting on the bottle
        1   u8   sip as a whole percent of the bottle (older firmware)
        2   u16  non-zero on a real record, zero on an empty one
        4   i32  seconds between the sip and this notification
        8   u16  calibrated EMPTY mark
        10  u16  calibrated FULL mark
        12  u16  level before the sip
        14  u16  level after the sip

    A frame shorter than 16 bytes carries only byte 0.
    """
    data = bytes(data)
    if not data:
        return SipFrame(remaining=0, raw=data)
    if len(data) < SIP_FRAME_LEN:
        return SipFrame(remaining=data[0], raw=data)
    remaining, percent, marker, seconds_ago, low, high, start, stop = (
        struct.unpack_from("<BBHiHHHH", data)
    )
    return SipFrame(
        remaining=remaining,
        percent=percent,
        marker=marker,
        seconds_ago=seconds_ago,
        low=low,
        high=high,
        start=start,
        stop=stop,
        raw=data,
    )


# --- Other reads -----------------------------------------------------------


def parse_weight(data: bytes | bytearray) -> int | None:
    """The live weight characteristic: the first two bytes, big-endian."""
    if len(data) < 2:
        return None
    return struct.unpack_from(">H", bytes(data))[0]


def weight_left_ml(reading: int, low: int, high: int, bottle_ml: float) -> float | None:
    """Turn a weight reading into mL using the marks from the latest sip frame.

    Readings outside the marks (plus a 10% margin) mean the bottle is on its
    charger, tilted or mid-pour, and are discarded.
    """
    span = high - low
    if span <= 0:
        return None
    margin = span * WEIGHT_MARK_MARGIN
    if reading < low - margin or reading > high + margin:
        return None
    share = min(1.0, max(0.0, (reading - low) / span))
    return share * bottle_ml


@dataclass(frozen=True)
class ChargeState:
    charging: bool
    charged: bool
    needs_calibration: bool


def parse_commands_state(data: bytes | bytearray) -> ChargeState | None:
    """Byte 1 of COMMANDS: 0x20 charging, 0x10 charged. Byte 0 bit 0x08: wants calibration."""
    if len(data) < 2:
        return None
    return ChargeState(
        charging=bool(data[1] & 0x20),
        charged=bool(data[1] & 0x10),
        needs_calibration=bool(data[0] & 0x08),
    )


def parse_battery(data: bytes | bytearray) -> int | None:
    if not data:
        return None
    value = data[0]
    return value if 0 <= value <= 100 else None


def parse_text(data: bytes | bytearray | None) -> str | None:
    if not data:
        return None
    text = bytes(data).split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
    return text or None


# --- Command builders ------------------------------------------------------


def _u16_be(value: int) -> bytes:
    return struct.pack(">H", max(0, min(0xFFFF, int(round(value)))))


def cmd_today_total(total_ml: float, firmware: Firmware) -> bytes:
    """Today's total in hundredths of the reference bottle (high byte first)."""
    reference = (
        REFERENCE_BOTTLE_ML_OLD if (firmware.major or 99) <= 7 else REFERENCE_BOTTLE_ML
    )
    return bytes([CMD_TODAY_TOTAL]) + _u16_be(total_ml / reference * 100)


def cmd_goal(goal_ml: float, bottle_ml: float) -> bytes:
    """Daily goal in hundredths of *this* bottle's size (high byte first)."""
    if bottle_ml <= 0:
        raise ValueError("bottle size must be positive")
    return bytes([CMD_GOAL]) + _u16_be(goal_ml / bottle_ml * 100)


def cmd_clock(seconds_since_midnight: int) -> bytes:
    """The bottle has no clock: tell it the time of day (written to SCHEDULE)."""
    return bytes([0x77, 0, 0, 0]) + struct.pack("<I", seconds_since_midnight % 86400)


def cmd_glow(style: str) -> bytes:
    return bytes([GLOW_STYLES[style]])


def colour_bytes(name: str) -> bytes:
    a, b = GLOW_COLOURS[name]
    return struct.pack("<HH", a, b)


def steel_settings_with_colour(current: bytes, name: str) -> bytes:
    """Steel bottles keep [size u16][colour A][colour B] in SETTINGS.

    The size is written back exactly as read.
    """
    if len(current) < 2:
        raise ValueError("SETTINGS read too short to preserve the bottle size")
    return bytes(current[:2]) + colour_bytes(name)


def choose_sip_characteristic(available: set[str]) -> str | None:
    """Pick the characteristic sips arrive on, from the GATT table the bottle shows.

    The modern path needs USER_DATA *and* SCHEDULE or COMMANDS: USER_DATA on its
    own has never been seen to stream.
    """
    available = {u.lower() for u in available}
    if USER_DATA in available and (SCHEDULE in available or COMMANDS in available):
        return USER_DATA
    if SIPS in available:
        return SIPS
    return None


# --- Glow reminders --------------------------------------------------------
#
# The bottle holds twelve reminder rows and has no clock of its own: it is told
# the time of day, and glows at a row's time if today's total is behind that
# row's share of the goal. Row layout (8 bytes)::
#
#     0   u8   slot, 0-11
#     1   u8   glow style (modern firmware) / 1 if the time already passed today (older)
#     2   u8   pace, low byte  } share of the bottle you should have drunk by then,
#     3   u8   pace, high byte } as a percentage; ff ff = glow regardless
#     4   u32  seconds since midnight, little-endian (0 with zero pace = blank row)

SCHEDULE_SLOTS = 12
SECONDS_IN_DAY = 86400
GOAL_GLOW_ON = bytes([0x93, 0x3D])  # strobe when the goal is reached
GOAL_GLOW_OFF = bytes([0x92])


@dataclass(frozen=True)
class ReminderPlan:
    """What the reminders need. The bottle keeps only the rows; this lives on our side."""

    goal_ml: float
    wake_s: int
    bed_s: int
    interval_min: int = 60
    style: str = "bright"
    always: bool = False  # glow at every reminder, even when on pace
    goal_glow: bool = True

    @property
    def count(self) -> int:
        interval = self.interval_min * 60
        if interval <= 0:
            return 0
        span = (self.bed_s - self.wake_s) % SECONDS_IN_DAY
        return min(SCHEDULE_SLOTS, span // interval)

    def times(self) -> list[int]:
        interval = self.interval_min * 60
        return [
            (self.wake_s + (n + 1) * interval) % SECONDS_IN_DAY
            for n in range(self.count)
        ]


def schedule_is_modern(fw: Firmware) -> bool:
    return fw.family in (Family.NORDIC, Family.TELINK) or (fw.minor or 0) > 7


def schedule_rows(
    plan: ReminderPlan | None, fw: Firmware, bottle_ml: float, now_s: int
) -> list[bytes]:
    """All twelve rows. ``plan=None`` gives twelve blank rows (reminders off)."""
    modern = schedule_is_modern(fw)
    modulus = 255 if modern else 256  # as the official app encodes it
    # A reminder past midnight would compare against a total that has just
    # started again, and glow at someone about to go to bed: leave it out.
    times = [t for t in plan.times() if t >= plan.wake_s] if plan else []
    rows = []
    for slot in range(SCHEDULE_SLOTS):
        if slot >= len(times) or plan is None:
            rows.append(bytes([slot]) + bytes(7))
            continue
        second = times[slot]
        percent = plan.goal_ml * (slot + 1) / (len(times) + 1) / bottle_ml * 100
        low = int(percent % modulus) & 0xFF
        high = int((percent / 256) % modulus) & 0xFF
        if plan.always:
            low = high = 0xFF
        if second == 0:
            low = high = 0
        second_field = (
            GLOW_STYLES[plan.style] if modern else (1 if now_s > second else 0)
        )
        rows.append(bytes([slot, second_field, low, high]) + struct.pack("<I", second))
    return rows


def cmd_sip_glow(on: bool) -> bytes:
    return bytes([SIP_GLOW_ON if on else SIP_GLOW_OFF])


def settings_writes(
    *,
    fw: Firmware,
    bottle_ml: float,
    today_ml: float | None,
    goal_ml: float | None,
    now_s: int,
    plan: ReminderPlan | None,
    write_rows: bool,
    sip_glow: bool | None,
) -> list[tuple[str, bytes]]:
    """Every write for one sync, in the order the bottle expects.

    1. today's total, 2. goal glow, 3. goal, 4. clock (skipped once the goal is
    met and the goal glow is on, so the bottle is left to its own strobe),
    5. the twelve rows (only when they changed, or ``plan`` is None to wipe),
    6. sip glow.

    ``today_ml`` or ``goal_ml`` None: that value isn't written. A plan needs both.
    """
    if plan is not None and (today_ml is None or goal_ml is None):
        raise ValueError("Reminders need today's total and the goal")
    writes: list[tuple[str, bytes]] = []
    if today_ml is not None:
        writes.append((COMMANDS, cmd_today_total(today_ml, fw)))
    if plan is not None or write_rows:
        goal_glow = plan.goal_glow if plan else False
        writes.append((SCHEDULE, GOAL_GLOW_ON if goal_glow else GOAL_GLOW_OFF))
    if goal_ml is not None:
        writes.append((COMMANDS, cmd_goal(goal_ml, bottle_ml)))
    if plan is not None and not (plan.goal_glow and today_ml >= goal_ml):
        writes.append((SCHEDULE, cmd_clock(now_s)))
    if write_rows:
        writes.extend(
            (SCHEDULE, row) for row in schedule_rows(plan, fw, bottle_ml, now_s)
        )
    if sip_glow is not None:
        writes.append((COMMANDS, cmd_sip_glow(sip_glow)))
    return writes


def expected_by_now(goal_ml: float, wake_s: int, bed_s: int, now_s: int) -> float:
    """How much should have been drunk by ``now_s`` if drinking evenly from wake to bed.

    Today's total starts again at midnight. So for someone who goes to bed after
    midnight, the day's drinking runs from waking up to midnight, and nothing is
    expected in the small hours: those belong to a total that has just started.
    """
    if now_s < wake_s:
        return 0.0
    end = bed_s if bed_s > wake_s else SECONDS_IN_DAY
    if now_s >= end:
        return goal_ml
    return goal_ml * (now_s - wake_s) / (end - wake_s)
