import json
from datetime import UTC, datetime

import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.hidrate_hybrid.cloud import (
    BASE_URL,
    CloudAuthError,
    HidrateCloud,
    build_sip_body,
)

LOGIN = {"objectId": "u1", "sessionToken": "r:abc"}


async def test_login_and_fetch(hass, aioclient_mock):
    aioclient_mock.post(f"{BASE_URL}/login", json=LOGIN)
    aioclient_mock.get(
        f"{BASE_URL}/users/me", json={"objectId": "u1", "dailyGoal": 2500}
    )
    aioclient_mock.post(
        f"{BASE_URL}/classes/Sip",
        json={
            "results": [
                {
                    "objectId": "s1",
                    "amount": 120,
                    "time": {"__type": "Date", "iso": "2026-12-03T15:00:00.000Z"},
                    "clientSipId": "x",
                }
            ]
        },
    )
    aioclient_mock.post(
        f"{BASE_URL}/classes/Day",
        json={
            "results": [{"objectId": "d1", "date": "2026-12-03", "totalAmount": 900}]
        },
    )

    cloud = HidrateCloud(async_get_clientsession(hass), "me@example.com", "pw")
    snap = await cloud.async_fetch(datetime(2026, 12, 2, tzinfo=UTC), "2026-12-03")
    assert cloud.session_token == "r:abc"
    assert snap.sips == [
        {
            "id": "s1",
            "time": datetime(2026, 12, 3, 15, tzinfo=UTC),
            "amount_ml": 120.0,
            "client_id": "x",
        }
    ]
    assert snap.day.total_ml == 900 and snap.user_goal_ml == 2500

    # session token sent on later calls, never the password
    _, _, body, headers = aioclient_mock.mock_calls[1]
    assert headers["X-Parse-Session-Token"] == "r:abc"


async def test_bad_password(hass, aioclient_mock):
    aioclient_mock.post(
        f"{BASE_URL}/login",
        status=404,
        json={"code": 101, "error": "Invalid username/password."},
    )
    cloud = HidrateCloud(async_get_clientsession(hass), "me@example.com", "nope")
    with pytest.raises(CloudAuthError):
        await cloud.async_login()


async def test_upload_skips_existing(hass, aioclient_mock):
    aioclient_mock.post(
        f"{BASE_URL}/classes/Sip", json={"results": [{"objectId": "already"}]}
    )
    cloud = HidrateCloud(
        async_get_clientsession(hass), "a", "b", session_token="t", user_id="u1"
    )
    cid = await cloud.async_upload_sip(
        client_id="ha-1",
        when=datetime(2026, 12, 3, tzinfo=UTC),
        local_date="2026-12-03",
        amount_ml=100,
        serial="SN",
        time_zone="UTC",
        marks=None,
    )
    assert cid == "already"
    assert len(aioclient_mock.mock_calls) == 1  # looked, did not post


def test_sip_body_shape():
    body = build_sip_body(
        user_id="u1",
        day_id="d1",
        when=datetime(2026, 12, 3, 15, tzinfo=UTC),
        amount_ml=157.049,
        client_id="ha-1",
        serial="SN",
        time_zone="America/New_York",
        marks=(1, 2, 3, 4),
    )
    assert body["time"] == {"__type": "Date", "iso": "2026-12-03T15:00:00.000Z"}
    assert body["amount"] == 157.0
    assert body["user"]["className"] == "_User" and body["day"]["objectId"] == "d1"
    assert (body["min"], body["max"], body["start"], body["stop"]) == (1, 2, 3, 4)
    json.dumps(body)
