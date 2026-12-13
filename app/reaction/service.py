"""Reaction read side: features and state for a cluster's tickers at time t, point in time (HLD §5.1.6).

Computed on read from candles: the same candles always give the same answer, so nothing is stored here.
The pipeline (milestone 6) stores the result on every candidate.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.models import EventCluster, EventClusterVersion, Instrument
from app.db.repos import market as market_repo
from app.ingest.calendar import TradingCalendar
from app.reaction.features import Reaction, compute_reaction, in_session

BARS_PER_DAY = 75
INDEX = "NIFTY"


async def version_as_of(session: AsyncSession, cluster_id: int, t: datetime) -> EventClusterVersion | None:
    stmt = (
        select(EventClusterVersion)
        .where(EventClusterVersion.cluster_id == cluster_id, EventClusterVersion.available_at <= t)
        .order_by(EventClusterVersion.version.desc())
        .limit(1)
    )
    return await session.scalar(stmt)


async def reaction_as_of(
    session: AsyncSession,
    cfg: AppConfig,
    calendar: TradingCalendar,
    cluster_id: int,
    t: datetime,
    *,
    symbol: str | None = None,
) -> tuple[EventCluster, list[Reaction]] | None:
    """None when the cluster does not exist or was not available at ``t``."""
    cluster = await session.get(EventCluster, cluster_id)
    if cluster is None or cluster.first_available_at > t:
        return None
    v = await version_as_of(session, cluster_id, t)
    if v is None:
        return None
    tz = ZoneInfo(cfg.timezone)
    rc = cfg.reaction
    delay = cfg.market_data.candle_available_delay_s
    dirs: dict[str, int] = (v.evidence or {}).get("directions") or {}
    published = cluster.first_seen
    out_of_session = not in_session(published, tz, cfg.session.market_open, cfg.session.market_close,
                                    calendar.is_trading_day)  # fmt: skip
    # enough 5-minute history for RVOL plus the days between the news and t
    days_since = max(0, (t.astimezone(tz).date() - published.astimezone(tz).date()).days)
    n5 = BARS_PER_DAY * (rc.rvol_days + 2 + days_since)
    # daily candles of the sessions before the event day (a 1d candle is stamped 00:00 IST of its day)
    event_day = datetime.combine(published.astimezone(tz).date(), datetime.min.time(), tz)
    before_day = min(t, event_day + timedelta(seconds=delay + 1))
    index_bars = await market_repo.candles_as_of(session, INDEX, "5m", t, n5, delay)
    index_daily = await market_repo.candles_as_of(session, INDEX, "1d", before_day, 40, delay)
    syms = [s for s in cluster.symbols if symbol is None or s == symbol]
    inst = {
        i.symbol: i for i in (await session.scalars(select(Instrument).where(Instrument.symbol.in_(syms))))
    }
    sector_cache: dict[str, list] = {}
    out: list[Reaction] = []
    for sym in syms:
        bars = await market_repo.candles_as_of(session, sym, "5m", t, n5, delay)
        daily = await market_repo.candles_as_of(session, sym, "1d", before_day, 40, delay)
        sec = inst[sym].sector_index if sym in inst else None
        if sec and sec not in sector_cache:
            sector_cache[sec] = await market_repo.candles_as_of(session, sec, "5m", t, n5, delay)
        out.append(
            compute_reaction(
                sym,
                int(dirs.get(sym, v.direction or 0)),
                published,
                cluster.first_available_at,
                t,
                rc,
                tz,
                bars=bars,
                index_bars=index_bars,
                sector_bars=sector_cache.get(sec, []) if sec else [],
                daily=daily,
                index_daily=index_daily,
                out_of_session=out_of_session,
            )  # fmt: skip
        )
    return cluster, out
