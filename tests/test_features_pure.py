"""Reminders, pacing, history and app deletions: pure logic."""

from datetime import UTC, date, datetime, timedelta

import pytest

from custom_components.hidrate_hybrid import protocol as p
from custom_components.hidrate_hybrid.history import DailyHistory
from custom_components.hidrate_hybrid.ledger import (
    SOURCE_CLOUD,
    UPLOAD_PENDING,
    Ledger,
    Sip,
)

H = 3600
STEEL = p.Firmware.parse("53.63")  # minor > 7: modern rows
OLD = p.Firmware.parse("12.4")  # older rows: byte 1 = "already passed today"


def plan(**kw):
    base = dict(goal_ml=2000, wake_s=7 * H, bed_s=22 * H, interval_min=60)
    base.update(kw)
    return p.ReminderPlan(**base)


def test_reminder_times_fit_between_wake_and_bed():
    assert plan().count == 12  # 15 hours / 60 min = 15, capped at 12 slots
    assert plan(interval_min=120).times() == [
        9 * H,
        11 * H,
        13 * H,
        15 * H,
        17 * H,
        19 * H,
        21 * H,
    ]
    # overnight day: wake 20:00, bed 02:00
    assert plan(wake_s=20 * H, bed_s=2 * H, interval_min=120).times() == [
        22 * H,
        0,
        2 * H,
    ]


def test_modern_row_bytes():
    rows = p.schedule_rows(plan(interval_min=120), STEEL, 600, now_s=8 * H)
    assert len(rows) == 12 and all(len(r) == 8 for r in rows)
    # slot 0 at 09:00: 2000 * 1/8 / 600 * 100 = 41.67% of the bottle
    assert rows[0] == bytes([0, 0xB4, 41, 0]) + (9 * H).to_bytes(4, "little")
    assert rows[7] == bytes([7]) + bytes(7)  # unused slots are blank


def test_older_row_marks_passed_times():
    rows = p.schedule_rows(plan(interval_min=120), OLD, 600, now_s=10 * H)
    assert rows[0][1] == 1  # 09:00 already passed
    assert rows[1][1] == 0  # 11:00 still to come


def test_always_and_wipe():
    assert p.schedule_rows(plan(always=True), STEEL, 600, 0)[0][2:4] == b"\xff\xff"
    assert p.schedule_rows(None, STEEL, 600, 0) == [
        bytes([n]) + bytes(7) for n in range(12)
    ]


def test_settings_write_order():
    writes = p.settings_writes(
        fw=STEEL,
        bottle_ml=600,
        today_ml=500,
        goal_ml=2000,
        now_s=12 * H,
        plan=plan(),
        write_rows=True,
        sip_glow=True,
    )
    targets = [(t, d[0]) for t, d in writes]
    assert targets[:4] == [
        (p.COMMANDS, 0x21),
        (p.SCHEDULE, 0x93),
        (p.COMMANDS, 0x22),
        (p.SCHEDULE, 0x77),
    ]
    assert len(writes) == 4 + 12 + 1
    assert writes[-1] == (p.COMMANDS, bytes([0xB1]))


def test_clock_skipped_once_goal_met_with_goal_glow():
    writes = p.settings_writes(
        fw=STEEL,
        bottle_ml=600,
        today_ml=2100,
        goal_ml=2000,
        now_s=12 * H,
        plan=plan(),
        write_rows=False,
        sip_glow=None,
    )
    assert all(d[0] != 0x77 for _, d in writes)


def test_no_plan_no_rows_only_totals():
    writes = p.settings_writes(
        fw=STEEL,
        bottle_ml=600,
        today_ml=0,
        goal_ml=2000,
        now_s=0,
        plan=None,
        write_rows=False,
        sip_glow=None,
    )
    assert [d[0] for _, d in writes] == [0x21, 0x22]


def test_unknown_values_are_not_written():
    kw = dict(fw=STEEL, bottle_ml=600, now_s=0, plan=None, write_rows=False)
    only_total = p.settings_writes(today_ml=100, goal_ml=None, sip_glow=None, **kw)
    assert [d[0] for _, d in only_total] == [0x21]
    assert p.settings_writes(today_ml=None, goal_ml=None, sip_glow=None, **kw) == []
    glow_only = p.settings_writes(today_ml=None, goal_ml=None, sip_glow=False, **kw)
    assert glow_only == [(p.COMMANDS, bytes([0xB0]))]


def test_reminders_refuse_an_unknown_goal():
    with pytest.raises(ValueError):
        p.settings_writes(
            fw=STEEL,
            bottle_ml=600,
            today_ml=100,
            goal_ml=None,
            now_s=0,
            plan=plan(),
            write_rows=True,
            sip_glow=None,
        )


def test_expected_by_now():
    assert p.expected_by_now(2000, 7 * H, 22 * H, 6 * H) == 0
    assert p.expected_by_now(2000, 7 * H, 22 * H, int(14.5 * H)) == 1000
    assert p.expected_by_now(2000, 7 * H, 22 * H, 23 * H) == 2000


def test_streaks_and_averages():
    h = DailyHistory()
    today = date(2026, 12, 10)
    for n, total in enumerate([2100, 2500, 1000, 2000, 2200, 2300]):  # oldest first
        h.record(today - timedelta(days=6 - n), total, 2000)
    h.record(today, 500, 2000)
    assert h.streak(today) == 3  # yesterday + 2 before; today not met yet, not broken
    h.record(today, 2000, 2000)
    assert h.streak(today) == 4
    assert h.best_streak() == 4
    assert h.average(today) == round((2100 + 2500 + 1000 + 2000 + 2200 + 2300) / 6, 1)
    assert DailyHistory.from_dict(h.to_dict()).streak(today) == 4


def test_deleted_in_app_is_removed():
    t0 = datetime(2026, 12, 3, 12, tzinfo=UTC)
    led = Ledger()
    led.merge_cloud_sips(
        [
            {"id": "a", "time": t0, "amount_ml": 100},
            {"id": "b", "time": t0 + timedelta(hours=1), "amount_ml": 200},
        ]
    )
    led.sips.append(Sip("ha-x", t0, 50, "bottle", cloud_id="c", upload=UPLOAD_PENDING))
    gone = led.remove_deleted_in_cloud({"a"}, window_start=t0 - timedelta(hours=1))
    assert [s.cloud_id for s in gone] == ["b"]  # "c" is still uploading: kept
    # outside the window asked about: kept
    assert (
        led.remove_deleted_in_cloud(set(), window_start=t0 + timedelta(hours=5)) == []
    )
    assert {s.cloud_id for s in led.sips} == {"a", "c"}
    assert led.sips[0].source == SOURCE_CLOUD
