"""Repository for market-level intelligence: macro observations (point in time) and market_bias runs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import EventCluster, EventClusterVersion, MacroSnapshot, MarketBias, NewsItem


async def latest_macro(
    session: AsyncSession, instruments: Sequence[str], t: datetime
) -> dict[str, MacroSnapshot]:
    """Each instrument's latest observation that had been fetched by ``t`` (point in time)."""
    t = ensure_utc(t)
    stmt = (
        select(MacroSnapshot)
        .where(
            MacroSnapshot.instrument.in_(list(instruments)),
            MacroSnapshot.ts <= t,
            MacroSnapshot.fetched_at <= t,
        )  # fmt: skip
        .order_by(MacroSnapshot.instrument, MacroSnapshot.ts.desc())
        .ext(distinct_on(MacroSnapshot.instrument))
    )
    return {r.instrument: r for r in (await session.scalars(stmt)).all()}


async def macro_history(
    session: AsyncSession, instrument: str, t: datetime, limit: int
) -> list[MacroSnapshot]:
    """An instrument's observations fetched by ``t``, newest first."""
    t = ensure_utc(t)
    stmt = (
        select(MacroSnapshot)
        .where(MacroSnapshot.instrument == instrument, MacroSnapshot.ts <= t, MacroSnapshot.fetched_at <= t)
        .order_by(MacroSnapshot.ts.desc())
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


async def macro_headlines(
    session: AsyncSession, since: datetime, t: datetime, limit: int
) -> list[tuple[int, datetime, str, str]]:
    """Macro clusters first seen in [since, t] and available by t: (cluster id, first seen, publisher,
    headline of the latest version available at t), newest first."""
    t = ensure_utc(t)
    latest = (
        select(EventClusterVersion.cluster_id, EventClusterVersion.headline)
        .where(EventClusterVersion.available_at <= t)
        .order_by(EventClusterVersion.cluster_id, EventClusterVersion.version.desc())
        .ext(distinct_on(EventClusterVersion.cluster_id))
        .subquery()
    )
    pub = (
        select(NewsItem.cluster_id, NewsItem.publisher, NewsItem.source)
        .where(NewsItem.cluster_id.is_not(None))
        .order_by(NewsItem.cluster_id, NewsItem.fetched_at)
        .ext(distinct_on(NewsItem.cluster_id))
        .subquery()
    )
    stmt = (
        select(EventCluster.id, EventCluster.first_seen, pub.c.publisher, pub.c.source, latest.c.headline)
        .join(latest, latest.c.cluster_id == EventCluster.id)
        .join(pub, pub.c.cluster_id == EventCluster.id)
        .where(
            EventCluster.scope == "macro",
            EventCluster.first_seen >= ensure_utc(since),
            EventCluster.first_available_at <= t,
        )  # fmt: skip
        .order_by(EventCluster.first_seen.desc())
        .limit(limit)
    )
    return [(r[0], r[1], r[2] or r[3], r[4]) for r in (await session.execute(stmt)).all()]


async def add_bias(session: AsyncSession, **values: Any) -> MarketBias:
    row = MarketBias(**values)
    session.add(row)
    await session.flush()
    return row


async def bias_as_of(session: AsyncSession, day: date, t: datetime) -> MarketBias | None:
    """The latest run for ``day`` made by ``t``."""
    stmt = (
        select(MarketBias)
        .where(MarketBias.trading_day == day, MarketBias.ts <= ensure_utc(t))
        .order_by(MarketBias.ts.desc(), MarketBias.id.desc())
        .limit(1)
    )
    return await session.scalar(stmt)


async def geo_history(session: AsyncSession, t: datetime, since: datetime, n: int) -> list[MarketBias]:
    """Up to ``n`` runs before ``t`` (and from ``since``) that had an LLM geo answer, newest first."""
    stmt = (
        select(MarketBias)
        .where(MarketBias.geo_available, MarketBias.ts < ensure_utc(t), MarketBias.ts >= ensure_utc(since))
        .order_by(MarketBias.ts.desc(), MarketBias.id.desc())
        .limit(n)
    )
    return list((await session.scalars(stmt)).all())


async def bias_runs(session: AsyncSession, day: date) -> list[MarketBias]:
    stmt = select(MarketBias).where(MarketBias.trading_day == day).order_by(MarketBias.ts, MarketBias.id)
    return list((await session.scalars(stmt)).all())
