"""NSE trading calendar (HLD §5.1.4 "Trading calendar", §11 "Trading calendar missing").

A weekday is a trading day unless trading_calendar lists it as a holiday. If no calendar rows
exist for the current year, weekdays are treated as trading days and an alert is raised.

Special sessions (Muhurat trading on Diwali, a weekend budget session) are not trading days: no pipeline
runs and no cards in them (HLD §5.1.4, off by default). NSE's holiday list marks the Muhurat day with an
asterisk; the times come in a later circular and go in ``calendar.special_sessions``. With times set, the
live feed records the session like any other.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

from app.core.clock import IST
from app.core.config import CalendarConfig
from app.ingest.http_policy import PoliteClient

log = logging.getLogger(__name__)

SOURCE = "nse_holiday_master"


def parse_holidays(data: dict[str, Any], segment: str, fetched_at: datetime) -> list[dict[str, Any]]:
    rows = []
    for h in data.get(segment, []) or []:
        try:
            d = datetime.strptime(h["tradingDate"], "%d-%b-%Y").date()  # noqa: DTZ007
        except (KeyError, ValueError):
            continue
        desc = (h.get("description") or "").strip()
        rows.append(
            {
                "date": d,
                "segment": segment,
                "is_holiday": True,
                "session_type": "special" if desc.endswith("*") else "normal",  # * = Muhurat trading that day
                "description": (h.get("description") or "").strip() or None,
                "source": SOURCE,
                "fetched_at": fetched_at,
            }
        )
    return rows


def with_special_sessions(
    rows: list[dict[str, Any]], cfg: CalendarConfig, fetched_at: datetime
) -> list[dict[str, Any]]:
    """Add the configured special sessions' times; a configured day not in NSE's list is added."""
    by_day = {r["date"]: r for r in rows}
    for sp in cfg.special_sessions:
        row = by_day.get(sp.date)
        if row is None:
            row = {"date": sp.date, "segment": cfg.segment, "is_holiday": False,
                   "description": sp.description, "source": "config", "fetched_at": fetched_at}  # fmt: skip
            rows.append(row)
            by_day[sp.date] = row
        row |= {"session_type": "special", "open_time": sp.open, "close_time": sp.close}
    for r in rows:
        r.setdefault("open_time", None)
        r.setdefault("close_time", None)
    return rows


def past_holiday_rows(cfg: CalendarConfig, fetched_at: datetime) -> list[dict[str, Any]]:
    """``calendar.past_holidays`` as calendar rows (years before NSE's current list, for replays and
    backfills), stored before NSE's own list so NSE wins on any overlap."""
    return [
        {"date": h.date, "segment": cfg.segment, "is_holiday": True,
         "session_type": "special" if h.muhurat else "normal", "open_time": None, "close_time": None,
         "description": h.description + (" *" if h.muhurat else ""), "source": "config",
         "fetched_at": fetched_at}
        for h in cfg.past_holidays
    ]  # fmt: skip


async def fetch_holidays(http: PoliteClient, cfg: CalendarConfig, now: datetime) -> list[dict[str, Any]]:
    res = await http.get(SOURCE, cfg.url, budget=50, headers={"Referer": "https://www.nseindia.com/"})
    return with_special_sessions(parse_holidays(json.loads(res.content), cfg.segment, now), cfg, now)


@dataclass(frozen=True)
class SpecialSession:
    date: date
    open: time | None  # None: marked by NSE, times not announced (or not configured) yet
    close: time | None
    description: str | None


class TradingCalendar:
    def __init__(self) -> None:
        self._holidays: set[date] = set()
        self._years: set[int] = set()
        self._warned_years: set[int] = set()
        self._special: dict[date, SpecialSession] = {}

    def load(self, holidays: list[date], specials: list[SpecialSession] | None = None) -> None:
        self._holidays = set(holidays)
        self._years = {d.year for d in holidays}
        if specials is not None:
            self._special = {s.date: s for s in specials}

    def special(self, d: date) -> SpecialSession | None:
        return self._special.get(d)

    def upcoming_specials(self, today: date, days: int) -> list[SpecialSession]:
        return sorted(
            (s for d, s in self._special.items() if 0 <= (d - today).days <= days), key=lambda s: s.date
        )

    def market_hours(self, d: date, normal_open: time, normal_close: time) -> tuple[time, time] | None:
        """When the market trades on ``d``: the normal session, a special session's times, or None."""
        if self.is_trading_day(d):
            return normal_open, normal_close
        sp = self._special.get(d)
        if sp is not None and sp.open is not None and sp.close is not None:
            return sp.open, sp.close
        return None

    def is_trading_day(self, d: date) -> bool:
        if d.year not in self._years and d.year not in self._warned_years:
            self._warned_years.add(d.year)
            log.error(
                "trading calendar missing for year; treating weekdays as trading days", extra={"year": d.year}
            )
        return d.weekday() < 5 and d not in self._holidays

    def is_trading_now(self, now: datetime) -> bool:
        return self.is_trading_day(now.astimezone(IST).date())
