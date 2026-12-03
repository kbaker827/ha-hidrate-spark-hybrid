"""Whole-integration tests with a fake bottle and a mocked cloud."""

import json
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid.cloud import BASE_URL
from custom_components.hidrate_hybrid.const import DOMAIN

from .fake_bottle import FakeBottle, frame

ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


@pytest.fixture
def bottle():
    # two sips of 60 mL each on a 600 mL bottle, 10 and 5 minutes ago
    return FakeBottle(
        records=[
            frame(1, 600, 1000, 2000, 1900, 1800),
            frame(0, 300, 1000, 2000, 1800, 1700),
        ]
    )


def patch_bottle(bottle):
    return (
        patch(
            "custom_components.hidrate_hybrid.coordinator.HidrateCoordinator._find_device",
            return_value=object(),
        ),
        patch(
            "custom_components.hidrate_hybrid.coordinator.connect",
            AsyncMock(return_value=bottle),
        ),
        patch(
            "custom_components.hidrate_hybrid.coordinator.bluetooth.async_register_callback",
            return_value=lambda: None,
        ),
    )


async def setup(hass, entry, bottle=None):
    entry.add_to_hass(hass)
    patches = patch_bottle(bottle or FakeBottle())
    with patches[0], patches[1], patches[2]:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


def state(hass, entity_id):
    return hass.states.get(entity_id).state


async def test_bluetooth_only(hass: HomeAssistant, bottle):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="HidrateSpark h2o1a2b3",
        data={"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"},
        options={"bottle_ml": 600},
    )
    await setup(hass, entry, bottle)
    assert state(hass, "sensor.hidratespark_h2o1a2b3_water_today") == "120.0"
    assert state(hass, "sensor.hidratespark_h2o1a2b3_sips_today") == "2"
    assert state(hass, "sensor.hidratespark_h2o1a2b3_last_sip") == "60.0"
    assert state(hass, "sensor.hidratespark_h2o1a2b3_battery") == "87"
    assert state(hass, "binary_sensor.hidratespark_h2o1a2b3_charging") == "on"
    assert (
        float(state(hass, "sensor.hidratespark_h2o1a2b3_goal_progress")) == 6.0
    )  # 120 / 2000
    # weight 1500 between marks 1000..2000 -> half of 600 mL
    assert state(hass, "sensor.hidratespark_h2o1a2b3_water_left_in_bottle") == "300.0"
    # no cloud entities in Bluetooth-only mode
    assert hass.states.get("sensor.hidratespark_h2o1a2b3_last_cloud_sync") is None
    # today's total + goal pushed to the bottle: 120/592 -> 20 hundredths; 2000/600 -> 333
    assert (
        "e3578b0d-caa7-46d6-b7c2-7331c08de044",
        bytes([0x21, 0, 20]),
    ) in bottle.writes
    assert (
        "e3578b0d-caa7-46d6-b7c2-7331c08de044",
        bytes([0x22, 0x01, 0x4D]),
    ) in bottle.writes


async def test_goal_number(hass: HomeAssistant, bottle):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data={"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"},
        options={"bottle_ml": 600},
    )
    await setup(hass, entry, bottle)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bottle_local_daily_goal", "value": 1200},
        blocking=True,
    )
    assert state(hass, "sensor.bottle_daily_goal") == "1200.0"
    assert state(hass, "sensor.bottle_goal_progress") == "10.0"


async def test_hybrid_merges_and_uploads(hass: HomeAssistant, aioclient_mock, bottle):
    now = dt_util.utcnow()
    phone_sip = {
        "objectId": "phone1",
        "amount": 250,
        "time": {
            "__type": "Date",
            "iso": (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        },
        "clientSipId": "from-phone",
    }
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": "u1"})
    created = []

    async def sip_handler(method, url, data):
        body = json.loads(data)
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse,
        )

        if body.get("_method") == "GET":
            if "clientSipId" in body["where"]:
                return AiohttpClientMockResponse(method, url, json={"results": []})
            return AiohttpClientMockResponse(method, url, json={"results": [phone_sip]})
        created.append(body)
        return AiohttpClientMockResponse(
            method, url, json={"objectId": f"new{len(created)}"}
        )

    aioclient_mock.post(f"{BASE_URL}/classes/Sip", side_effect=sip_handler)
    aioclient_mock.post(
        f"{BASE_URL}/classes/Day", json={"results": [{"objectId": "d1", "date": "x"}]}
    )
    aioclient_mock.post(f"{BASE_URL}/functions/calculatedaytotal", json={"result": 1})

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data={
            "mode": "hybrid",
            "address": ADDRESS,
            "local_name": "h2o1a2b3",
            "username": "me@example.com",
            "password": "pw",
        },
        options={"bottle_ml": 600, "upload_to_cloud": True},
    )
    await setup(hass, entry, bottle)

    # 250 from the phone + 2 x 60 from the bottle (if the phone sip is still today)
    expected = 120.0 + (
        250.0
        if (now - timedelta(hours=1)).astimezone(dt_util.get_default_time_zone()).date()
        == dt_util.now().date()
        else 0
    )
    assert float(state(hass, "sensor.bottle_water_today")) == expected
    # both bottle sips uploaded with their real marks, and nothing waiting
    assert len(created) == 2
    assert created[0]["clientSipId"].startswith("ha-") and created[0]["min"] == 1000
    assert state(hass, "sensor.bottle_sips_waiting_to_upload") == "0"
    # session token was saved for next time
    assert entry.data["session_token"] == "t"


async def test_cloud_down_bottle_still_works(
    hass: HomeAssistant, aioclient_mock, bottle
):
    aioclient_mock.post(f"{BASE_URL}/login", status=503)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data={
            "mode": "hybrid",
            "address": ADDRESS,
            "local_name": "h2o1a2b3",
            "username": "u",
            "password": "p",
        },
        options={"bottle_ml": 600, "upload_to_cloud": True},
    )
    await setup(hass, entry, bottle)
    assert state(hass, "sensor.bottle_water_today") == "120.0"
    assert state(hass, "sensor.bottle_sips_waiting_to_upload") == "2"
    assert hass.states.get("sensor.bottle_last_cloud_sync").attributes["last_error"]


async def test_bottle_out_of_range(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data={"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"},
        options={"bottle_ml": 600},
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.hidrate_hybrid.coordinator.HidrateCoordinator._find_device",
            return_value=None,
        ),
        patch(
            "custom_components.hidrate_hybrid.coordinator.bluetooth.async_register_callback",
            return_value=lambda: None,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert state(hass, "sensor.bottle_water_today") == "0.0"
    assert (
        "isn't in range"
        in hass.states.get("sensor.bottle_last_bottle_sync").attributes["last_error"]
    )


async def test_bad_password_starts_reauth(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(f"{BASE_URL}/login", status=404, json={"code": 101})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="cloud-u1",
        title="Account",
        data={"mode": "cloud", "username": "u", "password": "bad"},
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)
