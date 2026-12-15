from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db, require_user
from app.api.schemas import NewsOut, NewsPage
from app.ingest import service as ingest

router = APIRouter(prefix="/news", tags=["news"], dependencies=[Depends(require_user)])


@router.get("", response_model=NewsPage)
async def list_news(
    session: AsyncSession = Depends(db),
    source: str | None = None,
    source_type: str | None = Query(None, pattern="^(filing|news|policy|research|social|backfill)$"),
    symbol: str | None = Query(None, max_length=32),
    q: str | None = Query(None, max_length=200),
    linked: bool = Query(False, description="Only items linked to a universe stock or market-wide"),
    before_id: int | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> NewsPage:
    rows = await ingest.list_news(
        session, source=source, source_type=source_type, symbol=symbol, q=q, linked=linked,
        before_id=before_id, limit=limit,
    )  # fmt: skip
    items = [news_out(r) for r in rows]
    return NewsPage(items=items, next_before_id=rows[-1].id if len(rows) == limit else None)


def news_out(r) -> NewsOut:
    link = r.link or {}
    return NewsOut(
        id=r.id,
        source=r.source,
        source_type=r.source_type,
        publisher=r.publisher,
        source_category=r.source_category,
        headline=r.headline,
        body=r.body,
        url=r.url,
        symbol=r.symbol,
        published_at=r.published_at,
        fetched_at=r.fetched_at,
        available_at=r.available_at,
        ts_quality=r.ts_quality,
        source_lag_s=(r.fetched_at - r.published_at).total_seconds(),
        cluster_id=r.cluster_id,
        dedup_kind=r.dedup_kind,
        linked_symbols=list(link.get("symbols") or []),
    )
