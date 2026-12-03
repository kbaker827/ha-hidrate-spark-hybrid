"""One test per bug found in review, so they stay fixed."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from bleak.exc import BleakError
from homeassistant import config_entries
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid.cloud import (
    BASE_URL,
    CloudAuthError,
    CloudError,
    HidrateCloud,
)
from custom_components.hidrate_hybrid.const import DOMAIN

from .fake_bottle import FakeBottle, frame
from .test_init import ADDRESS, setup, state

DATA = {"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


def bottle_entry(options=None):
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Bottle",
        data=DATA,
        options=options or {"bottle_ml": 600},
    )


async def test_saving_data_does_not_reload(hass):
    """Bug: a new address or session token reloaded the whole integration."""
    entry = bottle_entry()
    await setup(hass, entry)
    coordinator = entry.runtime_data
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "address": "11:22:33:44:55:66"}
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is coordinator


async def test_changing_options_still_reloads(hass):
    entry = bottle_entry()
    await setup(hass, entry)
    coordinator = entry.runtime_data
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
        hass.config_entries.async_update_entry(entry, options={"bottle_ml": 946})
        await hass.async_block_till_done()
    assert entry.runtime_data is not coordinator
    assert entry.runtime_data.bottle_ml == 946


async def test_capitalised_second_identity_is_ignored(hass):
    """Bug: the bottle's "H2O…" second identity matched, flipping the address."""
    entry = bottle_entry()
    await setup(hass, entry)
    c = entry.runtime_data
    twin = BluetoothServiceInfo(
        name="H2O1A2B3",
        address="99:99:99:99:99:99",
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
    )
    assert not c._is_our_bottle(twin)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=twin
    )
    assert result["reason"] == "not_supported"


async def test_bluetooth_drop_during_subscribe_is_not_a_crash(hass):
    """Bug: a BleakError from start_notify escaped and made every entity unavailable."""

    class Flaky(FakeBottle):
        async def start_notify(self, uuid, cb):
            raise BleakError("disconnected")

    entry = bottle_entry()
    await setup(hass, entry, Flaky())
    assert (
        state(hass, "sensor.bottle_water_today") == "0.0"
    )  # available, not "unavailable"
    assert (
        "subscribe"
        in hass.states.get("sensor.bottle_last_bottle_sync").attributes["last_error"]
    )


async def test_forbidden_request_is_not_a_bad_password(hass, aioclient_mock):
    """Bug: a 403 permission refusal sent the user to re-enter their password."""
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "new"}
    )
    aioclient_mock.post(
        f"{BASE_URL}/classes/Day", status=403, json={"code": 119, "error": "forbidden"}
    )
    cloud = HidrateCloud(
        async_get_clientsession(hass), "a", "b", session_token="old", user_id="u1"
    )
    with pytest.raises(CloudError) as err:
        await cloud._ensure_day("u1", "2026-12-03")
    assert not isinstance(err.value, CloudAuthError)


async def test_wrong_password_is_still_auth_error(hass, aioclient_mock):
    aioclient_mock.post(f"{BASE_URL}/login", status=404, json={"code": 101})
    cloud = HidrateCloud(async_get_clientsession(hass), "a", "b")
    with pytest.raises(CloudAuthError):
        await cloud.async_login()


async def test_today_resets_at_midnight(hass, freezer):
    """Bug: "Water today" kept yesterday's total until the next sync."""
    tz = dt_util.get_default_time_zone()
    freezer.move_to(
        dt_util.start_of_local_day().replace(hour=23, minute=50).astimezone(tz)
    )
    entry = bottle_entry(options={"bottle_ml": 600, "ble_interval": 60})
    await setup(hass, entry, FakeBottle(records=[frame(0, 60, 1000, 2000, 1900, 1800)]))
    assert state(hass, "sensor.bottle_water_today") == "60.0"
    freezer.tick(timedelta(minutes=10, seconds=30))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert state(hass, "sensor.bottle_water_today") == "0.0"


async def test_device_page_gets_firmware(hass):
    """Bug: firmware/serial never reached the device page if learned after setup."""
    entry = bottle_entry()
    await setup(hass, entry, FakeBottle(firmware="80.18"))
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, ADDRESS)})
    assert device.sw_version == "80.18" and device.serial_number == "SN123"


async def test_retry_button_only_in_hybrid(hass):
    entry = bottle_entry()
    await setup(hass, entry)
    assert hass.states.get("button.bottle_retry_failed_uploads") is None


async def test_pending_announcements_are_bounded():
    """Bug: a bottle that only ever said "N waiting" kept us busy until the 3-minute cap."""

    class Teaser(FakeBottle):
        async def write_gatt_char(self, uuid, data, response=True):
            self.writes.append((uuid, bytes(data)))
            if uuid == getattr(self, "_char", None):
                self._send(bytes([5]))

    bottle = Teaser()
    session = ble_mod.BottleSession(bottle)
    await session.read_info()

    async def keep(_):
        pass

    assert await session.drain(keep) == []
    assert len(bottle.writes) <= ble_mod.MAX_REREQUESTS + 1
