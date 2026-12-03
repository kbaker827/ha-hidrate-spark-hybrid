"""The example automations in examples/automations load and do what they say."""

from pathlib import Path

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid.const import DOMAIN

from .test_init import ADDRESS, setup, state

EXAMPLES = Path(__file__).parent.parent / "examples" / "automations"

# The examples use the README's example bottle; the test bottle is "Bottle".
RENAME = {"sensor.hidratespark_h2o1a2b3_": "sensor.bottle_"}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


def load(name: str) -> dict:
    text = (EXAMPLES / name).read_text()
    for old, new in RENAME.items():
        text = text.replace(old, new)
    return yaml.safe_load(text)


async def setup_bottle(hass: HomeAssistant) -> None:
    await setup(
        hass,
        MockConfigEntry(
            domain=DOMAIN,
            unique_id=ADDRESS,
            title="Bottle",
            data={"mode": "bluetooth", "address": ADDRESS, "local_name": "h2o1a2b3"},
            options={"bottle_ml": 600},
        ),
    )


async def setup_automation(hass: HomeAssistant, config: dict) -> None:
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()
    automations = hass.states.async_all("automation")
    assert len(automations) == 1 and automations[0].state == "on"


def test_every_example_is_tested():
    assert sorted(p.name for p in EXAMPLES.glob("*.yaml")) == [
        "goal_reached_notification.yaml",
        "log_glass_with_nfc_tag.yaml",
    ]


async def test_goal_reached_notification(hass: HomeAssistant):
    notifications = async_mock_service(hass, "notify", "mobile_app_my_phone")
    await setup_bottle(hass)
    await setup_automation(hass, load("goal_reached_notification.yaml"))

    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 1500}, blocking=True
    )
    await hass.async_block_till_done()
    assert notifications == []  # 75%: not yet

    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 500}, blocking=True
    )
    await hass.async_block_till_done()
    assert len(notifications) == 1
    assert "2000 mL" in notifications[0].data["message"]

    # Already over the goal: another drink doesn't notify again.
    await hass.services.async_call(
        DOMAIN, "log_drink", {"amount_ml": 250}, blocking=True
    )
    await hass.async_block_till_done()
    assert len(notifications) == 1


async def test_log_glass_with_nfc_tag(hass: HomeAssistant):
    await setup_bottle(hass)
    config = load("log_glass_with_nfc_tag.yaml")
    await setup_automation(hass, config)

    hass.bus.async_fire("tag_scanned", {"tag_id": config["triggers"][0]["tag_id"]})
    await hass.async_block_till_done()
    assert state(hass, "sensor.bottle_water_today") == "250.0"
