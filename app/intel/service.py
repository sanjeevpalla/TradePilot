"""Read side of the Global Analyst for the API and CLI."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.repos import intel as repo
from app.ingest.calendar import TradingCalendar
from app.intel.worker import HEARTBEAT_KEY

HEARTBEAT_STALE_S = 120


def next_slot(cfg: AppConfig, calendar: TradingCalendar, now: datetime) -> datetime | None:
    """The next scheduled run, looking up to two weeks ahead."""
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    d: date = local.date()
    for _ in range(15):
        if calendar.is_trading_day(d):
            for s in sorted(cfg.global_analyst.run_at):
                at = datetime.combine(d, s, tz)
                if at > local:
                    return at
        d = date.fromordinal(d.toordinal() + 1)
    return None


async def status(
    session: AsyncSession, redis: Redis, cfg: AppConfig, calendar: TradingCalendar, now: datetime
) -> dict[str, Any]:
    beat = await redis.get(HEARTBEAT_KEY)
    beat_at = datetime.fromtimestamp(int(beat), now.tzinfo) if beat else None
    running = beat_at is not None and (now - beat_at).total_seconds() < HEARTBEAT_STALE_S
    day = now.astimezone(ZoneInfo(cfg.timezone)).date()
    latest = await repo.bias_as_of(session, day, now)
    return {
        "status": "ok" if running else ("down" if beat_at else "unknown"),
        "heartbeat_at": beat_at,
        "last_run_at": latest.ts if latest else None,
        "label": latest.label if latest else None,
        "runs_today": len(await repo.bias_runs(session, day)),
        "next_run_at": next_slot(cfg, calendar, now),
    }


def day_of(cfg: AppConfig, t: datetime) -> date:
    return t.astimezone(ZoneInfo(cfg.timezone)).date()
