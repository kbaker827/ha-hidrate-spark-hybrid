from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

from custom_components.hidrate_hybrid.cloud import BASE_URL
from custom_components.hidrate_hybrid.const import DOMAIN

BOTTLE = BluetoothServiceInfo(
    name="h2o1a2b3\x00\x00",
    address="AA:BB:CC:DD:EE:FF",
    rssi=-60,
    manufacturer_data={},
    service_data={},
    service_uuids=["45855422-6565-4cd7-a2a9-fe8af41b85e8"],
    source="local",
)

NO_SETUP = patch(
    "custom_components.hidrate_hybrid.async_setup_entry", return_value=True
)


async def test_bluetooth_only(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=BOTTLE
    )
    assert result["step_id"] == "bottle_size"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bottle_ml": 946}
    )
    assert result["type"] is FlowResultType.MENU
    with NO_SETUP:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "finish_bluetooth"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "HidrateSpark h2o1a2b3"
    assert result["data"] == {
        "mode": "bluetooth",
        "address": "AA:BB:CC:DD:EE:FF",
        "local_name": "h2o1a2b3",
    }
    assert result["options"] == {"bottle_ml": 946}


async def test_hybrid(hass, aioclient_mock):
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": "u1"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=BOTTLE
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bottle_ml": 621}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cloud_hybrid"}
    )
    assert result["step_id"] == "cloud_hybrid"
    with NO_SETUP:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "me@example.com", "password": "pw"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["mode"] == "hybrid"
    assert result["data"]["user_id"] == "u1"
    assert result["options"]["upload_to_cloud"] is True


async def test_cloud_only_bad_then_good(hass, aioclient_mock):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cloud_only"}
    )

    aioclient_mock.post(f"{BASE_URL}/login", status=404, json={"code": 101})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": "me@example.com", "password": "bad"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(
        f"{BASE_URL}/login", json={"objectId": "u1", "sessionToken": "t"}
    )
    aioclient_mock.get(f"{BASE_URL}/users/me", json={"objectId": "u1"})
    with NO_SETUP:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "me@example.com", "password": "pw"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["mode"] == "cloud"


async def test_no_bottles_nearby(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.hidrate_hybrid.config_flow.async_discovered_service_info",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "pick_bottle"}
        )
    assert (
        result["type"] is FlowResultType.ABORT
        and result["reason"] == "no_bottles_found"
    )
