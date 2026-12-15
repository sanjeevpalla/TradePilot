"""news_item repository. Recording inserts are idempotent on (source, source_uid)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pit import as_of
from app.db.models import NewsItem
from app.ingest.types import RawItem

_CHUNK = 500  # stays well under asyncpg's 32k bind-parameter limit


def _row(i: RawItem) -> dict:
    return {
        "source": i.source,
        "source_type": i.source_type,
        "publisher": i.publisher,
        "source_uid": i.source_uid,
        "source_category": i.source_category,
        "url": i.url,
        "headline": i.headline,
        "body": i.body,
        "symbol": i.symbol,
        "isin": i.isin,
        "content_hash": i.content_hash,
        "published_at": i.published_at,
        "fetched_at": i.fetched_at,
        "ts_quality": i.ts_quality,
        "raw": i.raw,
    }


async def insert_new(session: AsyncSession, items: Sequence[RawItem]) -> list[tuple[int, RawItem]]:
    """Insert items not already stored. Returns (id, item) for the newly inserted ones only."""
    by_key = {(i.source, i.source_uid): i for i in items}
    out: list[tuple[int, RawItem]] = []
    rows = [_row(i) for i in by_key.values()]
    for k in range(0, len(rows), _CHUNK):
        stmt = (
            pg_insert(NewsItem)
            .values(rows[k : k + _CHUNK])
            .on_conflict_do_nothing(constraint="uq_news_item_source_uid")
            .returning(NewsItem.id, NewsItem.source, NewsItem.source_uid)
        )
        for id_, source, uid in (await session.execute(stmt)).all():
            out.append((id_, by_key[(source, uid)]))
    return out


async def last_fetched_at(session: AsyncSession, source: str) -> datetime | None:
    return await session.scalar(select(func.max(NewsItem.fetched_at)).where(NewsItem.source == source))


async def recent_keys(session: AsyncSession, source: str, since: datetime) -> tuple[set[str], set[str]]:
    """URLs / uids and headline hashes of a source's items fetched since ``since`` (catch-up dedup)."""
    rows = (
        await session.execute(
            select(NewsItem.source_uid, NewsItem.url, NewsItem.content_hash).where(
                NewsItem.source == source, NewsItem.fetched_at >= since
            )
        )
    ).all()
    urls = {r.source_uid for r in rows} | {r.url for r in rows if r.url}
    return urls, {r.content_hash for r in rows}


async def available_news(session: AsyncSession, t: datetime, symbol: str | None = None) -> list[NewsItem]:
    """Point-in-time read: items usable by a decision at time t (HLD §5.1.6)."""
    stmt = select(NewsItem).order_by(NewsItem.available_at)
    if symbol is not None:
        stmt = stmt.where(NewsItem.symbol == symbol)
    return list((await session.scalars(as_of(stmt, NewsItem.available_at, t))).all())


async def list_news(
    session: AsyncSession,
    *,
    source: str | None = None,
    source_type: str | None = None,
    symbol: str | None = None,
    q: str | None = None,
    linked: bool = False,
    before_id: int | None = None,
    limit: int = 50,
) -> list[NewsItem]:
    """Latest published first (ties: latest stored), keyset-paged after the item ``before_id``. For the
    dashboard, not for decisions (no as_of filter). ``linked``: only items the gatekeeper kept (a universe
    stock or market-wide), not those it dropped or has not processed yet."""
    stmt = select(NewsItem).order_by(NewsItem.published_at.desc(), NewsItem.id.desc()).limit(limit)
    if linked:
        stmt = stmt.where(NewsItem.dedup_kind.is_not(None), NewsItem.dedup_kind != "dropped")
    if source:
        stmt = stmt.where(NewsItem.source == source)
    if source_type:
        stmt = stmt.where(NewsItem.source_type == source_type)
    if symbol:
        stmt = stmt.where(NewsItem.symbol == symbol)
    if q:
        stmt = stmt.where(NewsItem.headline.icontains(q, autoescape=True))
    if before_id:
        cur = select(NewsItem.published_at, NewsItem.id).where(NewsItem.id == before_id).subquery()
        stmt = stmt.where(tuple_(NewsItem.published_at, NewsItem.id) < select(cur).scalar_subquery())
    return list((await session.scalars(stmt)).all())


async def source_stats(session: AsyncSession, since: datetime) -> list[tuple[str, str, int, int, datetime]]:
    """(source, source_type, total, since_count, last_fetched_at) per source."""
    stmt = select(
        NewsItem.source,
        func.min(NewsItem.source_type),
        func.count(),
        func.count().filter(NewsItem.fetched_at >= since),
        func.max(NewsItem.fetched_at),
    ).group_by(NewsItem.source)
    return [tuple(r) for r in (await session.execute(stmt)).all()]


async def filing_legal_names(session: AsyncSession, symbols: Sequence[str]) -> dict[str, list[str]]:
    """Legal company names NSE put on filings (``sm_name``), per symbol: alias table candidates."""
    name = NewsItem.raw["sm_name"].astext
    rows = (
        await session.execute(
            select(NewsItem.symbol, name)
            .where(
                NewsItem.source == "nse_filings_json", NewsItem.symbol.in_(list(symbols)), name.is_not(None)
            )
            .distinct()
        )
    ).all()
    out: dict[str, list[str]] = {}
    for sym, n in rows:
        out.setdefault(sym, []).append(n.strip())
    return {k: sorted(set(v)) for k, v in out.items()}
