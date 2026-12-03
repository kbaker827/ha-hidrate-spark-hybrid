"""Per-day totals, for streaks, yesterday and averages. Pure Python."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

MAX_DAYS = 400


@dataclass
class DailyHistory:
    days: dict[str, dict[str, float]] = field(
        default_factory=dict
    )  # "YYYY-MM-DD" -> {total, goal}

    def to_dict(self) -> dict[str, Any]:
        return {"days": self.days}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> DailyHistory:
        return cls(dict((data or {}).get("days", {})))

    def record(self, day: date, total_ml: float, goal_ml: float) -> None:
        self.days[day.isoformat()] = {
            "total": round(float(total_ml), 1),
            "goal": round(float(goal_ml), 1),
        }
        if len(self.days) > MAX_DAYS:
            for old in sorted(self.days)[: len(self.days) - MAX_DAYS]:
                del self.days[old]

    def total(self, day: date) -> float | None:
        entry = self.days.get(day.isoformat())
        return entry["total"] if entry else None

    def met(self, day: date) -> bool:
        entry = self.days.get(day.isoformat())
        return bool(entry and entry["goal"] > 0 and entry["total"] >= entry["goal"])

    def streak(self, today: date) -> int:
        """Days in a row the goal was met, up to today.

        Today counts once it's met; until then the streak isn't broken by it.
        """
        count = 1 if self.met(today) else 0
        day = today - timedelta(days=1)
        while self.met(day):
            count += 1
            day -= timedelta(days=1)
        return count

    def best_streak(self) -> int:
        best = run = 0
        previous: date | None = None
        for key in sorted(self.days):
            day = date.fromisoformat(key)
            if self.met(day):
                run = run + 1 if previous and day - previous == timedelta(days=1) else 1
                best = max(best, run)
            else:
                run = 0
            previous = day
        return best

    def average(self, today: date, days: int = 7) -> float | None:
        """Average of the last ``days`` complete days that have data."""
        values = [
            t
            for n in range(1, days + 1)
            if (t := self.total(today - timedelta(days=n))) is not None
        ]
        return round(sum(values) / len(values), 1) if values else None
