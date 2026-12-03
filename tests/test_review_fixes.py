"""Regression tests for bugs found in review, and the features added with them."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid import protocol as p
from custom_components.hidrate_hybrid.cloud import BASE_URL
from custom_components.hidrate_hybrid.const import DOMAIN, MAX_RAW_FRAMES

from .fake_bottle import FakeBottle, frame
from .test_init import ADDRESS, setup, state

H = 3600
BT = {"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"}
HYBRID = {**BT, "mode": "hybrid", "username": "me@example.com", "password": "pw"}
NO_SETUP = patch(
    "custom_components.hidrate_hybrid.async_setup_entry", return_value=True
)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


def bottle_entry(data=BT, **options):
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data=data,
        options={"bottle_ml": 600, **options},
    )


def two_sips():
    return FakeBottle(
        records=[
            frame(1, 600, 1000, 2000, 1900, 1800),
            frame(0, 300, 1000, 2000, 1800, 1700),
        ]
    )


def mock_login(aioclient_mock, user_id="u1"):
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": user_id, "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": user_id})


# -- log_drink ----------------------------------------------------------------


async def test_log_drink_time_without_zone_is_local(hass: HomeAssistant, freezer):
    """The UI's date-time picker sends a time with no zone. It means local time."""
    await hass.config.async_set_time_zone("America/New_York")
    tz = dt_util.get_default_time_zone()
    freezer.move_to(dt_util.start_of_local_day().replace(hour=12).astimezone(tz))
    await setup(hass, bottle_entry())
    picked = dt_util.now().replace(hour=8, minute=0, second=0, microsecond=0)
    await hass.services.async_call(
        DOMAIN,
        "log_drink",
        {"amount_ml": 200, "time": picked.strftime("%Y-%m-%d %H:%M:%S")},
        blocking=True,
    )
    last = dt_util.parse_datetime(state(hass, "sensor.bottle_last_sip_time"))
    assert last == picked


async def test_log_drink_refuses_future_and_old_times(hass: HomeAssistant):
    await setup(hass, bottle_entry())
    for when in (
        dt_util.now() + timedelta(hours=2),
        dt_util.now() - timedelta(days=8),
    ):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                "log_drink",
                {"amount_ml": 200, "time": when.isoformat()},
                blocking=True,
            )
    assert state(hass, "sensor.bottle_water_today") == "0.0"


# -- statistics -----------------------------------------------------------------


async def test_daily_totals_are_total_with_midnight_reset(hass: HomeAssistant):
    """A sip deleted in the app lowers today's total. With TOTAL_INCREASING,
    statistics would read that drop as a meter reset and count the day twice."""
    await setup(hass, bottle_entry())
    for entity in ("sensor.bottle_water_today", "sensor.bottle_sips_today"):
        attrs = hass.states.get(entity).attributes
        assert attrs["state_class"] == "total"
        assert dt_util.parse_datetime(attrs["last_reset"]) == (
            dt_util.start_of_local_day()
        )


# -- hybrid mode with a rejected password -----------------------------------------


async def test_hybrid_rejected_password_keeps_bluetooth_working(
    hass: HomeAssistant, aioclient_mock
):
    """The README promises Bluetooth keeps working when the cloud breaks. A
    changed password used to fail every update, so no sip was read at all."""
    aioclient_mock.post(f"{BASE_URL}/login", status=404, json={"code": 101})
    entry = bottle_entry(HYBRID, upload_to_cloud=True)
    await setup(hass, entry, two_sips())
    assert state(hass, "sensor.bottle_water_today") == "120.0"
    assert state(hass, "sensor.bottle_sips_waiting_to_upload") == "2"
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)
    # It doesn't keep hammering the login while waiting for the new password.
    calls = aioclient_mock.call_count
    await entry.runtime_data.async_sync_now()
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == calls


async def test_cloud_only_rejected_password_still_fails_setup(
    hass: HomeAssistant, aioclient_mock
):
    aioclient_mock.post(f"{BASE_URL}/login", status=404, json={"code": 101})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cloud-u1",
        title="Account",
        data={"mode": "cloud", "username": "u", "password": "bad"},
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)


# -- memory and storage -----------------------------------------------------------


async def test_raw_frames_bounded_in_memory(hass: HomeAssistant):
    """Only the last frames were saved to disk, but the list in memory grew forever."""
    entry = bottle_entry()
    await setup(hass, entry)
    coordinator = entry.runtime_data
    coordinator.raw_frames = [{"t": "x", "hex": "00"}] * (MAX_RAW_FRAMES + 50)
    await setup_again(hass, entry, two_sips())
    assert len(coordinator.raw_frames) == MAX_RAW_FRAMES


async def setup_again(hass, entry, bottle):
    from .test_init import patch_bottle

    patches = patch_bottle(bottle)
    with patches[0], patches[1], patches[2]:
        await entry.runtime_data.async_sync_now()
        await hass.async_block_till_done()


async def test_removing_entry_deletes_its_storage(hass: HomeAssistant, hass_storage):
    entry = bottle_entry()
    await setup(hass, entry, two_sips())
    key = f"{DOMAIN}.{entry.entry_id}"
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


# -- reauth and reconfigure ---------------------------------------------------------


async def test_reauth_refuses_another_account(hass: HomeAssistant, aioclient_mock):
    mock_login(aioclient_mock, user_id="someone-else")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cloud-u1",
        title="Account",
        data={"mode": "cloud", "username": "u", "password": "old", "user_id": "u1"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "other@example.com", "password": "pw"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["password"] == "old"


async def test_reconfigure_adds_an_account_to_a_bluetooth_bottle(
    hass: HomeAssistant, aioclient_mock
):
    mock_login(aioclient_mock)
    entry = bottle_entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure_account"
    with NO_SETUP:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "me@example.com", "password": "pw"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["mode"] == "hybrid"
    assert entry.data["user_id"] == "u1"
    assert entry.data["address"] == ADDRESS


async def test_reconfigure_removes_the_cloud(hass: HomeAssistant):
    entry = bottle_entry({**HYBRID, "user_id": "u1", "session_token": "t"})
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    with NO_SETUP:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "reconfigure_remove_cloud"}
        )
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.data) == BT


# -- pacing for late sleepers -----------------------------------------------------


def test_nothing_expected_after_midnight_for_a_late_sleeper():
    """Wake 10:00, bed 02:00. Today's total restarts at midnight, so at 01:00
    nothing is due yet; it used to say 15/16 of the goal was."""
    assert p.expected_by_now(2000, 10 * H, 2 * H, 1 * H) == 0
    assert p.expected_by_now(2000, 10 * H, 2 * H, 17 * H) == 1000
    assert p.expected_by_now(2000, 10 * H, 2 * H, 23 * H) == pytest.approx(1857.1, 0.1)


def test_no_reminder_glows_after_midnight():
    plan = p.ReminderPlan(goal_ml=2000, wake_s=20 * H, bed_s=2 * H, interval_min=120)
    rows = p.schedule_rows(plan, p.Firmware.parse("53.63"), 600, now_s=0)
    used = [r for r in rows if r[1:] != bytes(7)]
    assert [int.from_bytes(r[4:], "little") for r in used] == [22 * H]
    # The one reminder left asks for half the goal: 1000 of 2000 on 600 mL.
    assert used[0][2] == int(2000 / 2 / 600 * 100)


# -- new sensor ---------------------------------------------------------------------


async def test_left_to_drink_today(hass: HomeAssistant):
    await setup(hass, bottle_entry())
    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 500}, blocking=True
    )
    assert state(hass, "sensor.bottle_left_to_drink_today") == "1500.0"
    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 2000}, blocking=True
    )
    assert state(hass, "sensor.bottle_left_to_drink_today") == "0.0"
