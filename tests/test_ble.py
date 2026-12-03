import pytest

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid import protocol as p
from custom_components.hidrate_hybrid.ble import BottleError, BottleSession

from .fake_bottle import FakeBottle, frame


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


async def drain(bottle):
    session = BottleSession(bottle)
    await session.read_info()
    got = []

    async def on_record(r):
        got.append(r)

    await session.drain(on_record)
    return session, got


async def test_modern_bottle_streams_all_records():
    bottle = FakeBottle(
        records=[
            frame(1, 60, 1000, 2000, 1900, 1800),
            frame(0, 30, 1000, 2000, 1800, 1700),
        ]
    )
    session, got = await drain(bottle)
    assert [round(r.frame.amount_ml(600)) for r in got] == [60, 60]
    assert session.info.serial == "SN123"
    assert (p.SIPS, bytes([0x57])) in bottle.writes
    assert all(w[1] != bytes([p.ACK]) for w in bottle.writes)


async def test_old_bottle_is_acknowledged_one_by_one():
    bottle = FakeBottle(
        firmware="12.4",
        needs_ack=True,
        records=[
            frame(1, 60, 1000, 2000, 1900, 1800),
            frame(0, 30, 1000, 2000, 1800, 1700),
        ],
    )
    _, got = await drain(bottle)
    assert len(got) == 2
    assert bottle.writes.count((p.SIPS, bytes([p.ACK]))) == 2
    assert (p.SIPS, bytes([0x55])) in bottle.writes


async def test_nothing_stored():
    _, got = await drain(FakeBottle(records=[]))
    assert got == []


async def test_record_saved_before_ack():
    """If saving fails, the bottle must not be told to forget the sip."""
    bottle = FakeBottle(
        firmware="12.4", needs_ack=True, records=[frame(0, 5, 1000, 2000, 1900, 1800)]
    )
    session = BottleSession(bottle)
    await session.read_info()

    async def boom(_):
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError):
        await session.drain(boom)
    assert (p.SIPS, bytes([p.ACK])) not in bottle.writes


async def test_unsupported_firmware_is_refused():
    bottle = FakeBottle(firmware="25.0", records=[frame(0, 5, 1000, 2000, 1900, 1800)])
    session = BottleSession(bottle)
    await session.read_info()
    with pytest.raises(BottleError):
        await session.drain(lambda r: None)
    assert bottle.writes == []


async def test_never_writes_dangerous_characteristics():
    bottle = FakeBottle()
    session = BottleSession(bottle)
    await session.read_info()
    for uuid in p.NEVER_WRITE:
        with pytest.raises(BottleError):
            await session.write(uuid, b"\x00")
    assert bottle.writes == []


async def test_status_and_controls():
    bottle = FakeBottle()
    session = BottleSession(bottle)
    await session.read_info()
    status = await session.read_status()
    assert status.battery == 87 and status.charge.charging and status.weight == 1500
    await session.glow("flash")
    await session.calibrate("empty")
    await session.write_many(
        [
            (p.COMMANDS, p.cmd_today_total(592, session.info.firmware)),
            (p.COMMANDS, p.cmd_goal(1242, 621)),
            (p.GLOW_COLOUR, b"\x00\x00\x00\x00"),  # this bottle has none: skipped
        ]
    )
    assert bottle.writes == [
        (p.GLOW_NOW, bytes([0x34])),
        (p.COMMANDS, bytes([0x40])),
        (p.COMMANDS, bytes([0x21, 0x00, 0x64])),
        (p.COMMANDS, bytes([0x22, 0x00, 0xC8])),
    ]
