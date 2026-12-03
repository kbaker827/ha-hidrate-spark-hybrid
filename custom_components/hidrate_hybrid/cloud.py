"""HidrateSpark cloud client (unofficial).

The HidrateSpark apps talk to a Parse Server at ``https://www.hidrateapp.com/parse``.
There is no public API: the endpoint, the application identifiers and the
``Day``/``Sip`` classes below were observed by the community (see
HungryBug/Hidratespark_Cloud_Sync). Hidrate can change any of this at any time,
which is why the Bluetooth path never depends on the cloud.

Only ``aiohttp`` is imported, so this module is testable without Home Assistant.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.hidrateapp.com/parse"

# Application-level identifiers shipped inside the official app. They identify
# the app to the Parse server; they are not anyone's account credentials.
PARSE_APPLICATION_ID = "a5Il6d0n6WWkLQwBzlxvpF5P7PEkUYkX045CRgwM"
PARSE_CLIENT_KEY = "mWasknCNtr9dSQGPwUBWb5u4Ilf8Qkeqkwz9Q4eL"

WATER_LIQUID_TYPE = "fOXhTEpCFI"  # LiquidTypeInfo the app uses for plain water

# Parse error codes
_INVALID_SESSION = 209
_OBJECT_NOT_FOUND = 101  # also returned for "invalid username/password"

# Field names on Day/User that might hold a goal or total. The cloud's schema
# isn't documented, so these are tried in order and the raw keys are exposed in
# diagnostics so they can be confirmed.
GOAL_KEYS = ("goal", "dailyGoal", "goalAmount", "hydrationGoal", "dailyHydrationGoal")
TOTAL_KEYS = ("totalAmount", "total", "amount", "totalHydration")

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class CloudError(Exception):
    """Something went wrong talking to the cloud. Safe to retry later."""


class CloudAuthError(CloudError):
    """The username/password or session were rejected."""


class CloudUncertainError(CloudError):
    """A write may or may not have been saved. Reconcile before retrying."""


@dataclass
class CloudDay:
    date: str
    object_id: str | None
    goal_ml: float | None
    total_ml: float | None
    raw_keys: list[str] = field(default_factory=list)


@dataclass
class CloudSnapshot:
    user_id: str
    sips: list[dict[str, Any]]
    day: CloudDay | None
    user_goal_ml: float | None
    user_keys: list[str] = field(default_factory=list)


def _first_number(obj: dict[str, Any] | None, keys: tuple[str, ...]) -> float | None:
    if not obj:
        return None
    for key in keys:
        value = obj.get(key)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value > 0
        ):
            return float(value)
    return None


def _parse_date(value: Any) -> datetime | None:
    if isinstance(value, dict) and value.get("__type") == "Date":
        value = value.get("iso")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def parse_date_value(when: datetime) -> dict[str, str]:
    """A Parse ``Date`` value."""
    iso = when.astimezone(UTC).isoformat(timespec="milliseconds")
    return {"__type": "Date", "iso": iso.replace("+00:00", "Z")}


def pointer(class_name: str, object_id: str) -> dict[str, str]:
    return {"__type": "Pointer", "className": class_name, "objectId": object_id}


def sip_from_cloud(row: dict[str, Any]) -> dict[str, Any] | None:
    """Turn a Parse ``Sip`` row into the ledger's cloud-sip shape."""
    when = _parse_date(row.get("time")) or _parse_date(row.get("createdAt"))
    amount = row.get("amount")
    if when is None or not isinstance(amount, (int, float)) or not row.get("objectId"):
        return None
    return {
        "id": row["objectId"],
        "time": when,
        "amount_ml": float(amount),
        "client_id": row.get("clientSipId"),
    }


def build_sip_body(
    *,
    user_id: str,
    day_id: str,
    when: datetime,
    amount_ml: float,
    client_id: str,
    serial: str | None,
    time_zone: str,
    marks: tuple[int, int, int, int] | None,
) -> dict[str, Any]:
    """The body of a new ``Sip`` row, shaped like the app's own."""
    body: dict[str, Any] = {
        "user": pointer("_User", user_id),
        "day": pointer("Day", day_id),
        "time": parse_date_value(when),
        "amount": round(float(amount_ml), 1),
        "clientSipId": client_id,
        "hydrationImpact": 1,
        "liquidTypeInfo": pointer("LiquidTypeInfo", WATER_LIQUID_TYPE),
        "timeZone": time_zone,
    }
    if serial:
        body["bottleSerialNumber"] = serial
    if marks:
        low, high, start, stop = marks
        body.update({"min": low, "max": high, "start": start, "stop": stop})
    return body


class HidrateCloud:
    """A small Parse REST client for one HidrateSpark account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        *,
        installation_id: str | None = None,
        session_token: str | None = None,
        user_id: str | None = None,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self.installation_id = installation_id or str(uuid.uuid4())
        self.session_token = session_token
        self.user_id = user_id
        self._lock = asyncio.Lock()

    # -- transport --------------------------------------------------------

    def _headers(self, *, login: bool = False) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "X-Parse-Application-Id": PARSE_APPLICATION_ID,
            "X-Parse-Client-Key": PARSE_CLIENT_KEY,
            "X-Parse-Installation-Id": self.installation_id,
        }
        if login:
            headers["X-Parse-Revocable-Session"] = "1"
        elif self.session_token:
            headers["X-Parse-Session-Token"] = self.session_token
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        login: bool = False,
        retry_auth: bool = True,
    ) -> Any:
        try:
            async with self._session.request(
                method,
                BASE_URL + path,
                headers=self._headers(login=login),
                data=json.dumps(body) if body is not None else None,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                try:
                    result = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    result = None
        except (TimeoutError, aiohttp.ClientError) as err:
            raise CloudError(
                f"Could not reach HidrateSpark cloud: {type(err).__name__}"
            ) from None

        code = result.get("code") if isinstance(result, dict) else None
        if login:
            # Parse answers a wrong password with HTTP 404 / code 101.
            if code == _OBJECT_NOT_FOUND or status == 401:
                raise CloudAuthError("Invalid username or password")
        elif status in (401, 403) or code == _INVALID_SESSION:
            if retry_auth:
                # Probably an expired session: log in again and retry once.
                await self._login()
                return await self._request(method, path, body, retry_auth=False)
            # Refused even with a fresh session: a permission problem, not
            # the password. Don't send the user to re-enter credentials.
            raise CloudError(
                f"HidrateSpark refused the request (HTTP {status}, code {code})"
            )
        if status >= 400 or result is None:
            # Never include the response body: it can echo credentials.
            raise CloudError(f"HidrateSpark cloud error (HTTP {status}, code {code})")
        return result

    # -- auth -------------------------------------------------------------

    async def _login(self) -> None:
        result = await self._request(
            "POST",
            "/login",
            {"username": self._username, "password": self._password},
            login=True,
        )
        if (
            not isinstance(result, dict)
            or not result.get("sessionToken")
            or not result.get("objectId")
        ):
            raise CloudAuthError("Unexpected login response")
        self.session_token = result["sessionToken"]
        self.user_id = result["objectId"]

    async def async_login(self) -> str:
        """Log in (or confirm the stored session). Returns the user id."""
        async with self._lock:
            if not self.session_token:
                await self._login()
            me = await self._request("GET", "/users/me")
            if isinstance(me, dict) and me.get("objectId"):
                self.user_id = me["objectId"]
            assert self.user_id
            return self.user_id

    async def _ensure_login(self) -> str:
        if not self.session_token or not self.user_id:
            await self._login()
        assert self.user_id
        return self.user_id

    # -- reads ------------------------------------------------------------

    async def _query(
        self, class_name: str, where: dict[str, Any], **extra: Any
    ) -> list[dict[str, Any]]:
        body: dict[str, Any] = {
            "_method": "GET",
            "where": where,
            "limit": extra.pop("limit", 1000),
        }
        body.update(extra)
        result = await self._request("POST", f"/classes/{class_name}", body)
        rows = result.get("results") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            raise CloudError("Unexpected query response")
        return rows

    async def async_fetch(self, since: datetime, today: str) -> CloudSnapshot:
        """Sips since ``since`` plus today's ``Day`` row and the user's goal."""
        async with self._lock:
            user_id = await self._ensure_login()
            user = pointer("_User", user_id)
            rows = await self._query(
                "Sip",
                {"user": user, "time": {"$gte": parse_date_value(since)}},
                order="-time",
            )
            sips = [s for s in (sip_from_cloud(r) for r in rows) if s]

            day: CloudDay | None = None
            days = await self._query("Day", {"user": user, "date": today}, limit=1)
            if days:
                d = days[0]
                day = CloudDay(
                    date=today,
                    object_id=d.get("objectId"),
                    goal_ml=_first_number(d, GOAL_KEYS),
                    total_ml=_first_number(d, TOTAL_KEYS),
                    raw_keys=sorted(d.keys()),
                )
            me = await self._request("GET", "/users/me")
            return CloudSnapshot(
                user_id=user_id,
                sips=sips,
                day=day,
                user_goal_ml=_first_number(
                    me if isinstance(me, dict) else None, GOAL_KEYS
                ),
                user_keys=sorted(me.keys()) if isinstance(me, dict) else [],
            )

    # -- writes -----------------------------------------------------------

    async def _ensure_day(self, user_id: str, date: str) -> str:
        user = pointer("_User", user_id)
        days = await self._query("Day", {"user": user, "date": date}, limit=1)
        if days and days[0].get("objectId"):
            return days[0]["objectId"]
        created = await self._request(
            "POST",
            "/classes/Day",
            {"user": user, "date": date, "hidrateDateString": date},
        )
        if not isinstance(created, dict) or not created.get("objectId"):
            raise CloudError("Day row was not created")
        return created["objectId"]

    async def async_find_sip(self, client_id: str) -> str | None:
        """The cloud id of a sip we uploaded earlier, if it got there."""
        async with self._lock:
            user_id = await self._ensure_login()
            rows = await self._query(
                "Sip",
                {"user": pointer("_User", user_id), "clientSipId": client_id},
                limit=1,
            )
            return rows[0].get("objectId") if rows else None

    async def async_upload_sip(
        self,
        *,
        client_id: str,
        when: datetime,
        local_date: str,
        amount_ml: float,
        serial: str | None,
        time_zone: str,
        marks: tuple[int, int, int, int] | None,
    ) -> str:
        """Create a ``Sip`` row. Returns its cloud id.

        The caller must mark the sip as "attempted" *before* calling, and on
        :class:`CloudUncertainError` look it up with :meth:`async_find_sip`
        instead of posting again.
        """
        async with self._lock:
            user_id = await self._ensure_login()
            existing = await self._query(
                "Sip",
                {"user": pointer("_User", user_id), "clientSipId": client_id},
                limit=1,
            )
            if existing:
                return existing[0]["objectId"]
            day_id = await self._ensure_day(user_id, local_date)
            body = build_sip_body(
                user_id=user_id,
                day_id=day_id,
                when=when,
                amount_ml=amount_ml,
                client_id=client_id,
                serial=serial,
                time_zone=time_zone,
                marks=marks,
            )
            try:
                created = await self._request("POST", "/classes/Sip", body)
            except CloudAuthError:
                raise
            except CloudError as err:
                raise CloudUncertainError(str(err)) from None
            if not isinstance(created, dict) or not created.get("objectId"):
                raise CloudUncertainError("Sip save not confirmed")
            try:
                # Ask the server to recompute the day's total, as the app does.
                await self._request(
                    "POST", "/functions/calculatedaytotal", {"dayId": day_id}
                )
            except CloudError as err:
                _LOGGER.debug("Day total recalculation failed: %s", err)
            return created["objectId"]
