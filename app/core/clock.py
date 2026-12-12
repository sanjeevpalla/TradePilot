"""Session clock (HLD §5.1.4 polling tiers, §6.2 simulated clock for replay).

All stored timestamps are timezone-aware UTC. IST is used only for session logic and display.
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo

from app.core.config import Tier

IST = ZoneInfo("Asia/Kolkata")


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class SimClock:
    """Settable clock for replays and tests."""

    def __init__(self, start: datetime) -> None:
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        return self._now

    def set(self, t: datetime) -> None:
        self._now = ensure_utc(t)


def ensure_utc(t: datetime) -> datetime:
    if t.tzinfo is None:
        raise ValueError("naive datetime: every TradePilot timestamp must be timezone-aware")
    return t.astimezone(UTC)


def polling_tier(now: datetime, is_trading_day: bool, session_window: tuple[time, time]) -> Tier:
    """Session tier 08:00–16:00 IST on trading days; off_hours otherwise; holiday on non-trading days."""
    if not is_trading_day:
        return "holiday"
    local = now.astimezone(IST).time()
    start, end = session_window
    return "session" if start <= local < end else "off_hours"
