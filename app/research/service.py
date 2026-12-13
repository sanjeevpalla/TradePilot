"""Read side of the Researcher: S per ticker at any time t (point-in-time), and its status."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.repos import clusters as repo
from app.ingest.calendar import TradingCalendar
from app.research.sentiment import Component, TickerSentiment, age_start, score

HEARTBEAT_KEY = "worker:researcher"
HEARTBEAT_STALE_S = 120
LOOKBACK = timedelta(days=4)  # covers a long weekend of overnight news; older contributions have decayed


async def sentiment_as_of(
    session: AsyncSession,
    cfg: AppConfig,
    calendar: TradingCalendar,
    t: datetime,
    *,
    symbol: str | None = None,
) -> dict[str, TickerSentiment]:
    """S per ticker from each stock cluster's latest version available at ``t`` (HLD §5.1.6)."""
    tz = ZoneInfo(cfg.timezone)
    rows = await repo.versions_as_of(session, t, since=t - LOOKBACK, symbol=symbol, scope="stock")
    comps: list[Component] = []
    for c, v in rows:
        if v.direction is None:
            continue  # not assessed yet
        starts = age_start(c.first_seen, tz, cfg.session.market_open, cfg.session.market_close,
                           calendar.is_trading_day)  # fmt: skip
        dirs: dict[str, int] = (v.evidence or {}).get("directions") or {}
        for sym in c.symbols:
            if symbol is not None and sym != symbol:
                continue
            comps.append(
                Component(
                    c.id,
                    v.version,
                    sym,
                    v.headline,
                    v.event_type,
                    int(dirs.get(sym, v.direction)),
                    v.materiality,
                    v.novelty if v.novelty is not None else 1.0,
                    v.credibility_max,
                    v.source_count,
                    starts,
                    v.evidence_grade,
                )  # fmt: skip
            )
    return score(comps, t, cfg.researcher.half_life_min)


async def status(session: AsyncSession, redis: Redis, now: datetime) -> dict[str, Any]:
    st = await repo.research_stats(session, now - timedelta(hours=24))
    beat = await redis.get(HEARTBEAT_KEY)
    beat_at = datetime.fromtimestamp(int(beat), now.tzinfo) if beat else None
    running = beat_at is not None and (now - beat_at).total_seconds() < HEARTBEAT_STALE_S
    llm = await redis.hgetall("researcher:llm")
    return {
        "status": "ok" if running else ("down" if beat_at else "unknown"),
        "heartbeat_at": beat_at,
        "pending": st["pending"],
        "last_assessed_at": st["last_assessed_at"],
        "by_grade_24h": st["by_grade"],
        "by_direction_24h": st["by_direction"],
        "llm_mode": llm.get("mode", "unknown"),
    }
