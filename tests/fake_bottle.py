"""A fake bleak client that behaves like a HidrateSpark bottle."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from bleak.exc import BleakError

from custom_components.hidrate_hybrid import protocol as p


def frame(remaining, seconds_ago, low, high, start, stop, percent=0, marker=1):
    return (
        bytes([remaining, percent])
        + marker.to_bytes(2, "little")
        + seconds_ago.to_bytes(4, "little", signed=True)
        + b"".join(v.to_bytes(2, "little") for v in (low, high, start, stop))
    )


class FakeBottle:
    def __init__(
        self, firmware="53.63", records=(), chars=None, needs_ack=False, readable=None
    ):
        self.firmware = firmware
        self.records = list(records)
        self.needs_ack = needs_ack
        chars = chars or {
            p.SIPS,
            p.COMMANDS,
            p.SCHEDULE,
            p.FIRMWARE_REVISION,
            p.SERIAL_NUMBER,
            p.BATTERY_LEVEL,
            p.WEIGHT,
            p.GLOW_NOW,
        }
        self.services = [
            SimpleNamespace(characteristics=[SimpleNamespace(uuid=c) for c in chars])
        ]
        self.reads = readable or {
            p.FIRMWARE_REVISION: firmware.encode(),
            p.SERIAL_NUMBER: b"SN123",
            p.BATTERY_LEVEL: bytes([87]),
            p.COMMANDS: bytes.fromhex("80200000"),
            p.WEIGHT: (1500).to_bytes(2, "big"),
        }
        self.writes: list[tuple[str, bytes]] = []
        self._cb = None
        self._waiting_ack = False
        self.disconnected = False

    async def read_gatt_char(self, uuid):
        if uuid not in self.reads:
            raise BleakError("read not permitted")
        return bytearray(self.reads[uuid])

    async def start_notify(self, uuid, cb):
        self._cb = cb
        self._char = uuid

    async def stop_notify(self, uuid):
        self._cb = None

    def _send(self, data):
        asyncio.get_running_loop().call_soon(self._cb, None, bytearray(data))

    async def write_gatt_char(self, uuid, data, response=True):
        data = bytes(data)
        self.writes.append((uuid, data))
        if uuid != getattr(self, "_char", None):
            return
        if data[0] in (p.HISTORY_MODERN, p.HISTORY_LEGACY):
            if self._waiting_ack:
                # Not acknowledged: the bottle repeats the head record.
                self._send(self._head)
                return
            if not self.records:
                self._send(bytes([0]))
                return
            if self.needs_ack:
                self._head = self.records[0]
                self._waiting_ack = True
                self._send(self._head)
            else:
                # Modern bottles stream everything.
                while self.records:
                    self._send(self.records.pop(0))
        elif data[0] == p.ACK and self._waiting_ack:
            self.records.pop(0)
            self._waiting_ack = False

    async def disconnect(self):
        self.disconnected = True
