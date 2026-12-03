"""The sip ledger: one list of sips from the bottle and the cloud, de-duplicated.

Pure Python (no Home Assistant imports) so it is unit-testable.

Sources
-------
* ``bottle`` -- drained over Bluetooth. Draining is one-shot: the bottle forgets
  a sip once it has handed it over, so these records are precious and are kept
  with their raw bytes.
* ``cloud`` -- read from the HidrateSpark account. These include sips the
  official phone app synced, and sips this integration uploaded itself.

A bottle sip we upload is tagged with its ``client_id`` (sent to the cloud as
``clientSipId``). When the cloud later returns a sip with that ``clientSipId``
it is recognised as the same drink and not counted twice. Because draining is
one-shot, a sip the phone app synced can never also have been drained here, so
those two sources never overlap.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

MAX_RECORDS = 1000
DUPLICATE_WINDOW = timedelta(minutes=2)
FALLBACK_WINDOW = timedelta(seconds=5)
FALLBACK_ML = 0.5

SOURCE_BOTTLE = "bottle"
SOURCE_CLOUD = "cloud"
SOURCE_MANUAL = "manual"  # logged in Home Assistant with the log_drink action
DELETE_MARGIN = timedelta(minutes=1)

UPLOAD_NONE = "none"  # not wanted / not applicable
UPLOAD_PENDING = "pending"
UPLOAD_ATTEMPTED = "attempted"  # POST sent, outcome not yet confirmed
UPLOAD_DONE = "done"
UPLOAD_FAILED = "failed"


@dataclass
class Sip:
    client_id: str
    time: datetime  # timezone-aware, UTC
    amount_ml: float
    source: str
    left_ml: float | None = None
    raw_hex: str | None = None
    identity: tuple[int, int, int, int] | None = None  # low, high, start, stop marks
    cloud_id: str | None = None
    upload: str = UPLOAD_NONE
    upload_error: str | None = None
    upload_attempts: int = 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["time"] = self.time.isoformat()
        data["identity"] = list(self.identity) if self.identity else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Sip:
        data = dict(data)
        data["time"] = datetime.fromisoformat(data["time"])
        for key in ("identity",):
            if data.get(key):
                data[key] = tuple(data[key])
        known = {f for f in cls.__dataclass_fields__}  # tolerate future fields
        return cls(**{k: v for k, v in data.items() if k in known})


def make_client_id(
    serial: str | None, when: datetime, identity: Any, raw_hex: str | None
) -> str:
    """A stable id for a bottle sip, so retries and replays map to one record."""
    basis = f"{serial or '-'}|{int(when.timestamp())}|{identity}|{raw_hex or ''}"
    return "ha-" + hashlib.sha1(basis.encode()).hexdigest()[:20]


@dataclass
class Ledger:
    sips: list[Sip] = field(default_factory=list)

    # -- persistence ------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {"sips": [s.to_dict() for s in self.sips]}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Ledger:
        if not data:
            return cls()
        return cls([Sip.from_dict(s) for s in data.get("sips", [])])

    # -- adding -----------------------------------------------------------

    def _is_bottle_duplicate(self, sip: Sip) -> bool:
        for old in reversed(self.sips):
            if old.source != SOURCE_BOTTLE:
                continue
            if old.client_id == sip.client_id:
                return True
            gap = abs(old.time - sip.time)
            if (
                sip.identity
                and old.identity == sip.identity
                and gap <= DUPLICATE_WINDOW
            ):
                # A replayed record: same levels, but "seconds ago" has grown.
                return True
            if (
                not sip.identity
                and gap <= FALLBACK_WINDOW
                and abs(old.amount_ml - sip.amount_ml) <= FALLBACK_ML
            ):
                return True
        return False

    def add_bottle_sip(self, sip: Sip) -> bool:
        """Add a sip drained from the bottle. Returns False if it was a duplicate."""
        if self._is_bottle_duplicate(sip):
            return False
        self.sips.append(sip)
        self._trim()
        return True

    def merge_cloud_sips(self, cloud: Iterable[dict[str, Any]]) -> list[Sip]:
        """Merge sips read from the cloud. Returns the new ones.

        Each item: ``{"id", "time" (aware datetime), "amount_ml", "client_id"}``.
        """
        by_cloud_id = {s.cloud_id for s in self.sips if s.cloud_id}
        by_client = {s.client_id: s for s in self.sips}
        added: list[Sip] = []
        for item in cloud:
            cid = item.get("id")
            if not cid or cid in by_cloud_id:
                continue
            client_id = item.get("client_id")
            own = by_client.get(client_id) if client_id else None
            if own is not None:
                # One of ours that we uploaded: link it, don't double count.
                own.cloud_id = cid
                if own.upload in (UPLOAD_PENDING, UPLOAD_ATTEMPTED, UPLOAD_FAILED):
                    own.upload = UPLOAD_DONE
                    own.upload_error = None
                by_cloud_id.add(cid)
                continue
            sip = Sip(
                client_id=client_id or f"cloud-{cid}",
                time=item["time"],
                amount_ml=float(item["amount_ml"]),
                source=SOURCE_CLOUD,
                cloud_id=cid,
            )
            self.sips.append(sip)
            by_cloud_id.add(cid)
            added.append(sip)
        self.sips.sort(key=lambda s: s.time)
        self._trim()
        return added

    def remove_deleted_in_cloud(
        self, seen_ids: set[str], window_start: datetime
    ) -> list[Sip]:
        """Drop sips the cloud no longer has (deleted in the phone app).

        Only sips inside the window the cloud was asked about are considered,
        with a minute's margin at its edge, and never one still uploading.
        """
        gone = [
            s
            for s in self.sips
            if s.cloud_id
            and s.cloud_id not in seen_ids
            and s.time >= window_start + DELETE_MARGIN
            and s.upload not in (UPLOAD_PENDING, UPLOAD_ATTEMPTED)
        ]
        if gone:
            self.sips = [s for s in self.sips if s not in gone]
        return gone

    def add_manual(self, sip: Sip) -> None:
        self.sips.append(sip)
        self.sips.sort(key=lambda s: s.time)
        self._trim()

    def _trim(self) -> None:
        if len(self.sips) <= MAX_RECORDS:
            return
        # Never drop a bottle sip that still has to reach the cloud.
        keep_pending = [
            s for s in self.sips if s.upload in (UPLOAD_PENDING, UPLOAD_ATTEMPTED)
        ]
        rest = [s for s in self.sips if s not in keep_pending]
        rest = (
            rest[-(MAX_RECORDS - len(keep_pending)) :]
            if len(keep_pending) < MAX_RECORDS
            else []
        )
        self.sips = sorted(rest + keep_pending, key=lambda s: s.time)

    # -- reading ----------------------------------------------------------

    def for_day(self, day: date, tz: tzinfo) -> list[Sip]:
        return [s for s in self.sips if s.time.astimezone(tz).date() == day]

    def total_for_day(self, day: date, tz: tzinfo) -> float:
        return round(
            float(sum(max(0.0, s.amount_ml) for s in self.for_day(day, tz))), 1
        )

    def last_sip(self) -> Sip | None:
        return max(self.sips, key=lambda s: s.time) if self.sips else None

    def last_bottle_sip(self) -> Sip | None:
        bottle = [s for s in self.sips if s.source == SOURCE_BOTTLE]
        return max(bottle, key=lambda s: s.time) if bottle else None

    def pending_uploads(self) -> list[Sip]:
        return [s for s in self.sips if s.upload in (UPLOAD_PENDING, UPLOAD_ATTEMPTED)]

    def failed_uploads(self) -> list[Sip]:
        return [s for s in self.sips if s.upload == UPLOAD_FAILED]


def utcnow() -> datetime:
    return datetime.now(UTC)
