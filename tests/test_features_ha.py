"""New features, end to end inside Home Assistant."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid import protocol as p
from custom_components.hidrate_hybrid.cloud import BASE_URL
from custom_components.hidrate_hybrid.const import DOMAIN, EVENT_SIP

from .fake_bottle import FakeBottle, frame
from .test_init import ADDRESS, patch_bottle, setup, state

BT = {"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


def entry_for(data=BT, **options):
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data=data,
        options={"bottle_ml": 600, **options},
    )


def rows_in(bottle):
    return [
        d for t, d in bottle.writes if t == p.SCHEDULE and len(d) == 8 and d[0] != 0x77
    ]


async def sync_again(hass, entry, bottle):
    patches = patch_bottle(bottle)
    with patches[0], patches[1], patches[2]:
        await entry.runtime_data.async_sync_now()
        await hass.async_block_till_done()


async def test_reminders_written_once_then_wiped(hass: HomeAssistant):
    bottle = FakeBottle()
    entry = entry_for(reminders=True, reminder_interval=120)
    await setup(hass, entry, bottle)
    # Only the 2000 mL placeholder goal so far: no reminders, nothing written.
    assert rows_in(bottle) == [] and all(d[0] != 0x22 for _, d in bottle.writes)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bottle_local_daily_goal", "value": 1800},
        blocking=True,
    )
    await sync_again(hass, entry, bottle)
    assert len(rows_in(bottle)) == 12
    assert (p.COMMANDS, p.cmd_goal(1800, 600)) in bottle.writes
    assert (p.SCHEDULE, p.GOAL_GLOW_ON) in bottle.writes

    bottle.writes.clear()
    await sync_again(hass, entry, bottle)
    assert rows_in(bottle) == []  # unchanged plan: rows not rewritten
    assert any(
        d[0] == 0x77 for t, d in bottle.writes if t == p.SCHEDULE
    )  # clock still kept right

    # Turn reminders off: the next sync wipes the rows once.
    coordinator = entry.runtime_data
    coordinator.reminders = False
    bottle.writes.clear()
    await sync_again(hass, entry, bottle)
    assert rows_in(bottle) == [bytes([n]) + bytes(7) for n in range(12)]
    bottle.writes.clear()
    await sync_again(hass, entry, bottle)
    assert rows_in(bottle) == []


async def test_reminders_never_touched_if_never_enabled(hass: HomeAssistant):
    bottle = FakeBottle()
    await setup(hass, entry_for(), bottle)
    assert rows_in(bottle) == [] and all(t != p.SCHEDULE for t, _ in bottle.writes)


async def test_sip_events_and_logbook(hass: HomeAssistant):
    events = async_capture_events(hass, EVENT_SIP)
    bottle = FakeBottle(records=[frame(0, 60, 1000, 2000, 1900, 1800)])
    await setup(hass, entry_for(), bottle)
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["amount_ml"] == 60.0 and events[0].data["source"] == "bottle"
    assert events[0].data["device_id"]


async def test_log_drink_action(hass: HomeAssistant):
    events = async_capture_events(hass, EVENT_SIP)
    entry = entry_for()
    await setup(hass, entry)
    result = await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 250}, blocking=True, return_response=True
    )
    assert result["today_ml"] == 250.0
    assert state(hass, "sensor.bottle_water_today") == "250.0"
    assert events[-1].data["source"] == "manual"


async def test_log_drink_uploads_in_cloud_mode(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": "u1"})
    created = []

    async def sip_handler(method, url, data):
        body = json.loads(data)
        if body.get("_method") == "GET":
            return AiohttpClientMockResponse(method, url, json={"results": []})
        created.append(body)
        return AiohttpClientMockResponse(method, url, json={"objectId": "new"})

    aioclient_mock.post(f"{BASE_URL}/classes/Sip", side_effect=sip_handler)
    aioclient_mock.post(
        f"{BASE_URL}/classes/Day", json={"results": [{"objectId": "d1"}]}
    )
    aioclient_mock.post(f"{BASE_URL}/functions/calculatedaytotal", json={"result": 1})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cloud-u1",
        title="Account",
        data={"mode": "cloud", "username": "u", "password": "p"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 300}, blocking=True
    )
    assert len(created) == 1 and created[0]["amount"] == 300.0
    assert state(hass, "sensor.account_sips_waiting_to_upload") == "0"


async def test_behind_pace(hass: HomeAssistant, freezer):
    tz = dt_util.get_default_time_zone()
    freezer.move_to(
        dt_util.start_of_local_day().replace(hour=14, minute=30).astimezone(tz)
    )
    entry = entry_for()
    await setup(hass, entry)
    s = hass.states.get("binary_sensor.bottle_behind_pace")
    assert (
        s.state == "on" and s.attributes["expected_ml"] == 1000.0
    )  # half of 2000 by 14:30
    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 1000}, blocking=True
    )
    assert state(hass, "binary_sensor.bottle_behind_pace") == "off"


async def test_streak_and_yesterday(hass: HomeAssistant):
    entry = entry_for()
    entry.add_to_hass(hass)
    today = dt_util.now().date()
    with patch(
        "custom_components.hidrate_hybrid.coordinator.DailyHistory.from_dict"
    ) as from_dict:
        from custom_components.hidrate_hybrid.history import DailyHistory

        h = DailyHistory()
        for n in range(1, 4):
            h.record(today - timedelta(days=n), 2100, 2000)
        from_dict.return_value = h
        patches = patch_bottle(FakeBottle())
        with patches[0], patches[1], patches[2]:
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
    assert state(hass, "sensor.bottle_goal_streak") == "3"
    assert state(hass, "sensor.bottle_water_yesterday") == "2100.0"
    assert state(hass, "sensor.bottle_7_day_average") == "2100.0"


async def test_sip_glow_switch(hass: HomeAssistant):
    bottle = FakeBottle()
    entry = entry_for()
    await setup(hass, entry, bottle)
    patches = patch_bottle(bottle)
    with patches[0], patches[1], patches[2]:
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.bottle_glow_on_every_sip"},
            blocking=True,
        )
    assert (p.COMMANDS, bytes([0xB1])) in bottle.writes
    assert state(hass, "switch.bottle_glow_on_every_sip") == "on"


async def test_options_sections_are_flattened(hass: HomeAssistant):
    entry = entry_for()
    await setup(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    patches = patch_bottle(FakeBottle())
    with patches[0], patches[1], patches[2]:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "bottle_ml": 600,
                "ble_interval": 15,
                "push_totals": True,
                "day": {"wake_time": "06:30:00", "bed_time": "23:00:00"},
                "glow_reminders": {
                    "reminders": True,
                    "reminder_interval": 90,
                    "reminder_style": "spin",
                    "reminder_always": False,
                    "goal_glow": True,
                },
            },
        )
        await hass.async_block_till_done()
    assert (
        entry.options["wake_time"] == "06:30:00" and entry.options["reminders"] is True
    )
    assert entry.runtime_data.reminder_style == "spin"


async def test_deleted_in_app_disappears(hass: HomeAssistant, aioclient_mock):
    now = dt_util.utcnow()
    rows = [
        {
            "objectId": "s1",
            "amount": 400,
            "time": {
                "__type": "Date",
                "iso": (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
            },
        }
    ]
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": "u1"})

    async def sip_handler(method, url, data):
        return AiohttpClientMockResponse(method, url, json={"results": list(rows)})

    aioclient_mock.post(f"{BASE_URL}/classes/Sip", side_effect=sip_handler)
    aioclient_mock.post(f"{BASE_URL}/classes/Day", json={"results": []})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cloud-u1",
        title="Account",
        data={"mode": "cloud", "username": "u", "password": "p"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ledger = entry.runtime_data.ledger
    assert [s.cloud_id for s in ledger.sips] == ["s1"]
    rows.clear()  # deleted in the phone app
    await entry.runtime_data.async_sync_now()
    await hass.async_block_till_done()
    assert ledger.sips == []


async def test_first_cloud_sync_does_not_flood_events(
    hass: HomeAssistant, aioclient_mock
):
    events = async_capture_events(hass, EVENT_SIP)
    now = dt_util.utcnow()
    rows = [
        {
            "objectId": f"s{n}",
            "amount": 100,
            "time": {
                "__type": "Date",
                "iso": (now - timedelta(minutes=n)).isoformat().replace("+00:00", "Z"),
            },
        }
        for n in range(1, 4)
    ]
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": "u1"})

    async def sip_handler(method, url, data):
        return AiohttpClientMockResponse(method, url, json={"results": list(rows)})

    aioclient_mock.post(f"{BASE_URL}/classes/Sip", side_effect=sip_handler)
    aioclient_mock.post(f"{BASE_URL}/classes/Day", json={"results": []})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cloud-u1",
        title="Account",
        data={"mode": "cloud", "username": "u", "password": "p"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert events == []  # history already in the app isn't "new"
    rows.append(
        {
            "objectId": "new",
            "amount": 150,
            "time": {"__type": "Date", "iso": now.isoformat().replace("+00:00", "Z")},
        }
    )
    await entry.runtime_data.async_sync_now()
    await hass.async_block_till_done()
    assert [e.data["amount_ml"] for e in events] == [150.0]
    assert events[0].data["source"] == "cloud"


async def test_turning_uploads_on_backfills_recent_sips(hass: HomeAssistant):
    from custom_components.hidrate_hybrid.ledger import (
        UPLOAD_NONE,
        UPLOAD_PENDING,
        Ledger,
        Sip,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data={**BT, "mode": "hybrid", "username": "u", "password": "p"},
        options={"bottle_ml": 600, "upload_to_cloud": True},
    )
    from custom_components.hidrate_hybrid.coordinator import HidrateCoordinator

    entry.add_to_hass(hass)
    c = HidrateCoordinator(hass, entry)
    old = dt_util.utcnow() - timedelta(days=45)
    recent = dt_util.utcnow() - timedelta(days=2)
    stored = Ledger(
        [
            Sip("a", old, 100, "bottle"),
            Sip("b", recent, 100, "bottle"),
            Sip("c", recent, 100, "cloud", cloud_id="x"),
        ]
    )
    with patch.object(
        c._store, "async_load", return_value={"ledger": stored.to_dict()}
    ):
        await c.async_load()
    assert [s.upload for s in c.ledger.sips] == [
        UPLOAD_NONE,
        UPLOAD_PENDING,
        UPLOAD_NONE,
    ]


async def test_logbook_message(hass: HomeAssistant):
    from homeassistant.core import Event

    from custom_components.hidrate_hybrid.logbook import async_describe_events

    seen = {}
    async_describe_events(hass, lambda domain, event, fn: seen.setdefault(event, fn))
    msg = seen[EVENT_SIP](
        Event(EVENT_SIP, {"name": "Bottle", "amount_ml": 157.05, "source": "bottle"})
    )
    assert msg == {"name": "Bottle", "message": "drank 157 mL from the bottle"}


async def test_late_sip_updates_yesterday(hass: HomeAssistant):
    """A sip from yesterday drained after midnight must count for yesterday."""
    entry = entry_for()
    await setup(hass, entry)
    yesterday = dt_util.now() - timedelta(days=1)
    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 700, "time": yesterday}, blocking=True
    )
    assert state(hass, "sensor.bottle_water_yesterday") == "700.0"
