from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.hidrate_hybrid.ledger import (
    SOURCE_BOTTLE,
    SOURCE_CLOUD,
    UPLOAD_DONE,
    UPLOAD_PENDING,
    Ledger,
    Sip,
)

T0 = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)
KEY = (1000, 2000, 1800, 1700)


def bottle(t, amount=100.0, identity=KEY, cid=None):
    return Sip(
        client_id=cid or f"b-{t.timestamp()}-{amount}",
        time=t,
        amount_ml=amount,
        source=SOURCE_BOTTLE,
        identity=identity,
        upload=UPLOAD_PENDING,
    )


def test_replayed_record_is_dropped():
    led = Ledger()
    assert led.add_bottle_sip(bottle(T0))
    # same levels, "seconds ago" grew so the computed time shifted
    assert not led.add_bottle_sip(bottle(T0 + timedelta(seconds=40)))
    # same levels long after: a genuinely new sip
    assert led.add_bottle_sip(bottle(T0 + timedelta(hours=2)))


def test_fallback_window_without_levels():
    led = Ledger()
    assert led.add_bottle_sip(bottle(T0, 50, identity=None))
    assert not led.add_bottle_sip(
        bottle(T0 + timedelta(seconds=3), 50.2, identity=None)
    )
    assert led.add_bottle_sip(bottle(T0 + timedelta(seconds=3), 80, identity=None))


def test_cloud_merge_links_our_upload_and_adds_phone_sips():
    led = Ledger()
    led.add_bottle_sip(bottle(T0, 150, cid="ha-1"))
    added = led.merge_cloud_sips(
        [
            {
                "id": "c1",
                "time": T0,
                "amount_ml": 150,
                "client_id": "ha-1",
            },  # ours, uploaded
            {
                "id": "c2",
                "time": T0 + timedelta(hours=1),
                "amount_ml": 200,
                "client_id": "phone-x",
            },
        ]
    )
    assert len(added) == 1
    assert led.sips[0].cloud_id == "c1" and led.sips[0].upload == UPLOAD_DONE
    assert led.sips[1].source == SOURCE_CLOUD
    assert led.total_for_day(T0.date(), UTC) == 350
    # merging again changes nothing
    assert led.merge_cloud_sips([{"id": "c2", "time": T0, "amount_ml": 200}]) == []
    assert led.total_for_day(T0.date(), UTC) == 350


def test_days_follow_local_time():
    led = Ledger()
    late = datetime(2026, 12, 4, 4, 0, tzinfo=UTC)  # 20:00 on the 3rd in Los Angeles
    led.add_bottle_sip(bottle(late, 100))
    la = ZoneInfo("America/Los_Angeles")
    assert led.total_for_day(datetime(2026, 12, 3).date(), la) == 100
    assert led.total_for_day(datetime(2026, 12, 4).date(), la) == 0


def test_round_trip():
    led = Ledger()
    led.add_bottle_sip(bottle(T0))
    again = Ledger.from_dict(led.to_dict())
    assert again.sips[0].identity == KEY and again.sips[0].time == T0
