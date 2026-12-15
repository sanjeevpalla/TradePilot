"""Quarterly results XBRL (HLD §5.3.1): which stocks are wanted, stored filings, point-in-time reads."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import CorporateEvent, EventCluster, EventClusterVersion, FinancialResult

RESULTS = "results"


async def _results_clusters(
    session: AsyncSession, since: datetime, symbol: str | None = None, until: datetime | None = None
):
    stmt = (
        select(EventCluster)
        .join(
            EventClusterVersion,
            and_(
                EventClusterVersion.cluster_id == EventCluster.id,
                EventClusterVersion.version == EventCluster.latest_version,
            ),
        )
        .where(
            EventCluster.scope == "stock",
            EventCluster.first_seen >= ensure_utc(since),
            EventClusterVersion.event_type == RESULTS,
        )
    )
    if until is not None:
        stmt = stmt.where(EventCluster.first_available_at <= ensure_utc(until))
    if symbol is not None:
        stmt = stmt.where(EventCluster.symbols.contains([symbol]))
    return list((await session.scalars(stmt)).all())


async def results_wanted(
    session: AsyncSession, now: datetime, since: datetime, today: date
) -> dict[str, datetime]:
    """Stocks whose latest results filing is due: results news since ``since``, or a results board meeting
    today or yesterday. Value: the earliest such moment (a filing from a day before it on counts)."""
    want: dict[str, datetime] = {}
    for c in await _results_clusters(session, since, until=now):
        for sym in c.symbols:
            want[sym] = min(want.get(sym, c.first_seen), c.first_seen)
    rows = await session.execute(
        select(CorporateEvent.symbol, CorporateEvent.event_date).where(
            CorporateEvent.event_date.in_([today - timedelta(days=1), today]),
            CorporateEvent.event_type.in_(["results", "board_meeting"]),
            CorporateEvent.purpose.ilike("%result%"),
            CorporateEvent.first_seen_at <= ensure_utc(now),
        )
    )
    for sym, d in rows.all():
        at = datetime.combine(d, datetime.min.time(), now.tzinfo)
        want[sym] = min(want.get(sym, at), at)
    if not want:
        return {}
    have = await session.execute(
        select(FinancialResult.symbol, FinancialResult.filed_at).where(
            FinancialResult.symbol.in_(list(want)), FinancialResult.ts_assumed.is_(False)
        )
    )
    for sym, filed in have.all():
        if sym in want and filed >= want[sym] - timedelta(days=1):
            del want[sym]  # this quarter's filing is in
    return want


async def known_urls(session: AsyncSession, urls: Sequence[str]) -> set[str]:
    if not urls:
        return set()
    stmt = select(FinancialResult.xbrl_url).where(FinancialResult.xbrl_url.in_(list(urls)))
    return set((await session.scalars(stmt)).all())


async def save_result(session: AsyncSession, row: dict[str, Any]) -> bool:
    stmt = insert(FinancialResult).values(**row).on_conflict_do_nothing(index_elements=["xbrl_url"])
    return (await session.execute(stmt.returning(FinancialResult.xbrl_url))).scalar() is not None


async def requeue_results(session: AsyncSession, symbol: str, since: datetime) -> int:
    """Results clusters of ``symbol`` assessed before its XBRL arrived: the Researcher reads them again."""
    ids = [c.id for c in await _results_clusters(session, since, symbol)]
    if not ids:
        return 0
    await session.execute(update(EventCluster).where(EventCluster.id.in_(ids)).values(research_pending=True))
    return len(ids)


async def results_as_of(
    session: AsyncSession, symbol: str, t: datetime, days: int = 500
) -> list[FinancialResult]:
    """Point in time (HLD §5.1.6): the stock's filings available at ``t`` for quarters ending in the last
    ``days`` days, oldest first."""
    stmt = (
        select(FinancialResult)
        .where(
            FinancialResult.symbol == symbol,
            FinancialResult.available_at <= ensure_utc(t),
            FinancialResult.period_end >= (t - timedelta(days=days)).date(),
        )
        .order_by(FinancialResult.period_end, FinancialResult.filed_at)
    )
    return list((await session.scalars(stmt)).all())


__all__ = ["known_urls", "requeue_results", "results_as_of", "results_wanted", "save_result"]
