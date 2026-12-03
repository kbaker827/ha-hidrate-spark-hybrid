"""Byte-level tests. Frames are real captures published by the reference projects."""

import pytest

from custom_components.hidrate_hybrid import protocol as p

# 621 mL PRO, firmware 80.18 (loryanstrant docs/PROTOCOL.md)
REAL_FRAME = bytes.fromhex(
    "01 19 ea 00 04 00 00 00 75 87 2a 8b d7 89 e7 88 00 00 00 00"
)


def test_real_frame_decodes():
    f = p.parse_sip_frame(REAL_FRAME)
    assert (f.remaining, f.percent, f.marker, f.seconds_ago) == (1, 25, 234, 4)
    assert (f.low, f.high, f.start, f.stop) == (34677, 35626, 35287, 35047)
    assert f.has_record and f.marks_usable
    assert f.amount_ml(621) == pytest.approx(157.05, abs=0.05)
    assert f.left_ml(621) == pytest.approx(242.1, abs=0.1)
    assert not f.is_refill()


def test_short_frame_only_counts():
    f = p.parse_sip_frame(bytes([3]))
    assert f.remaining == 3 and not f.has_record


def test_empty_record():
    f = p.parse_sip_frame(bytes(16))
    assert not f.has_record


def test_frame_outside_its_marks_is_nothing():
    # both levels below the empty mark: shares clamp to 0 -> 0 mL, not a phantom bottle
    data = (
        bytes.fromhex("0000010005000000")
        + (1000).to_bytes(2, "little")
        + (2000).to_bytes(2, "little")
        + (900).to_bytes(2, "little")
        + (800).to_bytes(2, "little")
    )
    assert p.parse_sip_frame(data).amount_ml(621) == 0


def test_refill_is_negative_and_flagged():
    data = (
        bytes.fromhex("0000010005000000")
        + (1000).to_bytes(2, "little")
        + (2000).to_bytes(2, "little")
        + (1100).to_bytes(2, "little")
        + (1900).to_bytes(2, "little")
    )
    f = p.parse_sip_frame(data)
    assert f.amount_ml(600) < 0 and f.is_refill()


def test_percent_fallback_without_marks():
    data = bytes([0, 10, 10, 0, 5, 0, 0, 0]) + bytes(8)
    f = p.parse_sip_frame(data)
    assert f.has_record and not f.marks_usable
    assert f.amount_ml(1000) == pytest.approx(100)


@pytest.mark.parametrize(
    ("raw", "family", "history", "ack", "readable"),
    [
        ("53.63", p.Family.CYPRESS, 0x57, False, True),
        ("80.18", p.Family.NORDIC, 0x57, False, True),
        ("90.11", p.Family.NORDIC, 0x57, False, True),
        ("12.3", p.Family.OLDER_ACK, 0x55, True, True),
        ("7.30", p.Family.EARLIEST, 0x57, True, False),
        ("25.1", p.Family.OTHER_PRODUCT, 0x55, True, False),
        ("105.2", p.Family.TELINK, 0x55, True, True),
        ("garbage", p.Family.UNKNOWN, 0x57, False, False),
    ],
)
def test_firmware_families(raw, family, history, ack, readable):
    fw = p.Firmware.parse(raw)
    assert fw.family is family
    assert fw.history_byte == history
    assert fw.needs_ack is ack
    assert fw.can_read_sips is readable


def test_firmware_from_padded_bytes():
    assert p.Firmware.parse(b"90.11\x00\x00").major == 90


def test_calibrate_bytes():
    assert p.Firmware.parse("53.63").calibrate_empty_byte == 0x40
    assert p.Firmware.parse("12.1").calibrate_empty_byte == 0xA0


def test_commands_are_high_byte_first():
    fw = p.Firmware.parse("53.63")
    assert p.cmd_today_total(592, fw) == bytes([0x21, 0x00, 0x64])  # 100 hundredths
    assert p.cmd_today_total(710, p.Firmware.parse("7.1")) == bytes([0x21, 0x00, 0x64])
    assert p.cmd_goal(1242, 621) == bytes([0x22, 0x00, 0xC8])  # 200 hundredths
    assert p.cmd_clock(3600) == bytes([0x77, 0, 0, 0]) + (3600).to_bytes(4, "little")


def test_colours():
    assert p.colour_bytes("aqua") == bytes.fromhex("ff07e107")
    assert p.steel_settings_with_colour(
        bytes.fromhex("6d0200000000"), "aqua"
    ) == bytes.fromhex("6d02ff07e107")


def test_weight():
    assert p.parse_weight(bytes.fromhex("8aa7")) == 35495
    assert p.weight_left_ml(35000, 34000, 36000, 600) == pytest.approx(300)
    assert p.weight_left_ml(20000, 34000, 36000, 600) is None  # on the charger


def test_charge_state():
    s = p.parse_commands_state(bytes.fromhex("88200000"))
    assert s.charging and not s.charged and s.needs_calibration


def test_choose_characteristic():
    assert p.choose_sip_characteristic({p.SIPS, p.COMMANDS}) == p.SIPS
    assert p.choose_sip_characteristic({p.USER_DATA, p.SIPS, p.COMMANDS}) == p.USER_DATA
    assert p.choose_sip_characteristic({p.USER_DATA, p.SIPS}) == p.SIPS
    assert p.choose_sip_characteristic(set()) is None


def test_never_write_is_not_writable():
    assert not (p.NEVER_WRITE & p.WRITABLE)
