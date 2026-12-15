"""Entity review queue (HLD §5.1.4): LLM entity links to confirm and alias suggestions to approve."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EntityReview, NewsItem


async def queue_link(
    session: AsyncSession,
    *,
    item_id: int,
    method: str,
    symbol: str | None,
    candidates: Sequence[str],
    alias: str | None,
    now: datetime,
) -> None:
    """One row per item; an item processed again (rebuild) keeps its row and any decision on it."""
    stmt = insert(EntityReview).values(
        kind="link", method=method, item_id=item_id, symbol=symbol, candidates=list(candidates), alias=alias,
        created_at=now,
    )  # fmt: skip
    await session.execute(
        stmt.on_conflict_do_nothing(index_elements=["item_id"], index_where=EntityReview.kind == "link")
    )


async def queue_alias(session: AsyncSession, *, symbol: str, alias: str, now: datetime) -> bool:
    stmt = insert(EntityReview).values(
        kind="alias", method="suggest", symbol=symbol, alias=alias, created_at=now
    )
    res = await session.execute(
        stmt.on_conflict_do_nothing(
            index_elements=[EntityReview.symbol, func.lower(EntityReview.alias)],
            index_where=EntityReview.kind == "alias",
        ).returning(EntityReview.id)
    )
    return res.first() is not None


async def link_decision(session: AsyncSession, item_id: int) -> EntityReview | None:
    stmt = select(EntityReview).where(EntityReview.kind == "link", EntityReview.item_id == item_id)
    return (await session.scalars(stmt)).first()


async def approved_aliases(session: AsyncSession) -> list[tuple[str, str, datetime]]:
    """(symbol, alias, approved at) for every alias approved in the queue."""
    stmt = select(EntityReview.symbol, EntityReview.alias, EntityReview.decided_at).where(
        EntityReview.status == "approved",
        EntityReview.add_alias.is_(True),
        EntityReview.alias.is_not(None),
        EntityReview.symbol.is_not(None),
    )
    return [(r.symbol, r.alias, r.decided_at) for r in (await session.execute(stmt)).all()]


async def to_apply(session: AsyncSession, limit: int = 100) -> list[EntityReview]:
    stmt = (
        select(EntityReview)
        .where(EntityReview.status != "pending", EntityReview.applied_at.is_(None))
        .order_by(EntityReview.decided_at, EntityReview.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list((await session.scalars(stmt)).all())


async def mark_applied(session: AsyncSession, review_id: int, now: datetime) -> None:
    await session.execute(update(EntityReview).where(EntityReview.id == review_id).values(applied_at=now))


async def linked_by_llm(
    session: AsyncSession, since: datetime, until: datetime, per_symbol: int = 5
) -> dict[str, list[str]]:
    """{symbol: recent headlines} for items the LLM linked and the trader did not reject."""
    stmt = (
        select(EntityReview.symbol, NewsItem.headline)
        .join(NewsItem, NewsItem.id == EntityReview.item_id)
        .where(
            EntityReview.kind == "link",
            EntityReview.method == "llm",
            EntityReview.status != "rejected",
            EntityReview.created_at >= since,
            EntityReview.created_at <= until,
        )
        .order_by(EntityReview.created_at.desc())
    )
    out: dict[str, list[str]] = {}
    for sym, headline in (await session.execute(stmt)).all():
        if sym and len(out.setdefault(sym, [])) < per_symbol:
            out[sym].append(headline)
    return out


async def suggested_since(session: AsyncSession, since: datetime, until: datetime) -> set[str]:
    """Symbols that got an alias suggestion in [since, until]."""
    stmt = select(EntityReview.symbol).where(
        EntityReview.kind == "alias", EntityReview.created_at >= since, EntityReview.created_at <= until
    )
    return {s for s in (await session.scalars(stmt)).all() if s}


async def reviews(session: AsyncSession, *, pending: bool, limit: int) -> list[tuple[EntityReview, Any]]:
    """Rows with their item (None for an alias suggestion), pending oldest first, decided newest first."""
    stmt = select(EntityReview, NewsItem).outerjoin(NewsItem, NewsItem.id == EntityReview.item_id)
    if pending:
        stmt = stmt.where(EntityReview.status == "pending").order_by(EntityReview.created_at, EntityReview.id)
    else:
        stmt = stmt.where(EntityReview.status != "pending").order_by(EntityReview.decided_at.desc())
    return [(r, i) for r, i in (await session.execute(stmt.limit(limit))).all()]


async def count_pending(session: AsyncSession) -> dict[str, int]:
    stmt = (
        select(EntityReview.kind, func.count())
        .where(EntityReview.status == "pending")
        .group_by(EntityReview.kind)
    )
    return {k: n for k, n in (await session.execute(stmt)).all()}
