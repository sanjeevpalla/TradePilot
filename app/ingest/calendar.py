"""NSE trading calendar (HLD §5.1.4 "Trading calendar", §11 "Trading calendar missing").

A weekday is a trading day unless trading_calendar lists it as a holiday. If no calendar rows
exist for the current year, weekdays are treated as trading days and an alert is raised.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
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
        rows.append(
            {
                "date": d,
                "segment": segment,
                "is_holiday": True,
                "session_type": "normal",
                "description": (h.get("description") or "").strip() or None,
                "source": SOURCE,
                "fetched_at": fetched_at,
            }
        )
    return rows


async def fetch_holidays(http: PoliteClient, cfg: CalendarConfig, now: datetime) -> list[dict[str, Any]]:
    res = await http.get(SOURCE, cfg.url, budget=50, headers={"Referer": "https://www.nseindia.com/"})
    return parse_holidays(json.loads(res.content), cfg.segment, now)


class TradingCalendar:
    def __init__(self) -> None:
        self._holidays: set[date] = set()
        self._years: set[int] = set()
        self._warned_years: set[int] = set()

    def load(self, holidays: list[date]) -> None:
        self._holidays = set(holidays)
        self._years = {d.year for d in holidays}

    def is_trading_day(self, d: date) -> bool:
        if d.year not in self._years and d.year not in self._warned_years:
            self._warned_years.add(d.year)
            log.error(
                "trading calendar missing for year; treating weekdays as trading days", extra={"year": d.year}
            )
        return d.weekday() < 5 and d not in self._holidays

    def is_trading_now(self, now: datetime) -> bool:
        return self.is_trading_day(now.astimezone(IST).date())
