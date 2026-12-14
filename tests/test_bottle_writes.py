"""Syncs never overwrite the bottle's goal or total with values it didn't ask for."""

import pytest
from homeassistant.core import HomeAssistant

from custom_components.hidrate_hybrid import ble as ble_mod
from custom_components.hidrate_hybrid import protocol as p
from custom_components.hidrate_hybrid.const import DOMAIN
from custom_components.hidrate_hybrid.coordinator import HidrateData

from .fake_bottle import FakeBottle
from .test_features_ha import entry_for, sync_again
from .test_init import setup


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ble_mod, "WRITE_SPACING", 0)
    monkeypatch.setattr(ble_mod, "IDLE_TIMEOUT", 0.05)
    monkeypatch.setattr(ble_mod, "FIRST_FRAME_TIMEOUT", 0.1)


def commands(bottle):
    return [d for t, d in bottle.writes if t == p.COMMANDS]


async def test_push_totals_is_off_by_default(hass: HomeAssistant):
    bottle = FakeBottle()
    entry = entry_for()
    await setup(hass, entry, bottle)
    assert entry.runtime_data.push_totals is False
    assert all(d[0] not in (p.CMD_TODAY_TOTAL, p.CMD_GOAL) for d in commands(bottle))


async def test_push_totals_never_sends_the_placeholder_goal(hass: HomeAssistant):
    bottle = FakeBottle()
    await setup(hass, entry_for(push_totals=True), bottle)
    sent = commands(bottle)
    assert any(d[0] == p.CMD_TODAY_TOTAL for d in sent)
    assert all(d[0] != p.CMD_GOAL for d in sent)


async def test_goal_sent_once_the_user_sets_it(hass: HomeAssistant, hass_storage):
    bottle = FakeBottle()
    entry = entry_for(push_totals=True)
    await setup(hass, entry, bottle)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bottle_local_daily_goal", "value": 2000},
        blocking=True,
    )
    bottle.writes.clear()
    await sync_again(hass, entry, bottle)
    # 2000 typed in by the user is a real goal, even though it equals the placeholder.
    assert p.cmd_goal(2000, 600) in commands(bottle)
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["goal_set"] is True


async def test_cloud_goal_counts_as_known(hass: HomeAssistant):
    entry = entry_for()
    await setup(hass, entry)
    coordinator = entry.runtime_data
    assert coordinator.known_goal(HidrateData(goal_ml=2000)) is None
    cloud = HidrateData(goal_ml=2600, goal_source="cloud")
    assert coordinator.known_goal(cloud) == 2600


@pytest.mark.parametrize(("stored", "expected"), [(2000, False), (2500, True)])
async def test_goal_saved_before_upgrade(
    hass: HomeAssistant, hass_storage, stored, expected
):
    entry = entry_for()
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"goal_ml": stored},
    }
    await setup(hass, entry)
    assert entry.runtime_data.goal_set is expected
