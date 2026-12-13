"""Repositories for the learning loop (HLD §10.3): card reviews."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CardReview, TradeCard

REVIEWED = ("target", "sl", "break_even", "trail_stop", "force_exit")  # entered and closed


async def unreviewed_cards(session: AsyncSession, limit: int) -> list[TradeCard]:
    """Live cards that were entered and have closed, with no review yet, oldest first."""
    stmt = (
        select(TradeCard)
        .outerjoin(CardReview, CardReview.card_id == TradeCard.id)
        .where(
            CardReview.card_id.is_(None),
            TradeCard.replay_id.is_(None),
            TradeCard.status.in_(REVIEWED),
            TradeCard.triggered_at.is_not(None),
            TradeCard.closed_at.is_not(None),
            TradeCard.theoretical_r.is_not(None),
        )
        .order_by(TradeCard.closed_at)
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


async def add_review(session: AsyncSession, **values: Any) -> None:
    await session.execute(pg_insert(CardReview).values(**values).on_conflict_do_nothing())


async def reviews(
    session: AsyncSession, status: str, start: date | None, end: date | None, limit: int
) -> list[tuple[CardReview, TradeCard]]:
    stmt = select(CardReview, TradeCard).join(TradeCard, TradeCard.id == CardReview.card_id)
    if status == "pending":
        stmt = stmt.where(CardReview.reviewed_at.is_(None))
    elif status == "done":
        stmt = stmt.where(CardReview.reviewed_at.is_not(None))
    if start is not None:
        stmt = stmt.where(TradeCard.trading_day >= start)
    if end is not None:
        stmt = stmt.where(TradeCard.trading_day <= end)
    stmt = stmt.order_by(TradeCard.closed_at.desc()).limit(limit)
    return [(r, c) for r, c in (await session.execute(stmt)).all()]


async def get_review(session: AsyncSession, card_id: int) -> CardReview | None:
    return await session.get(CardReview, card_id)


async def confirm(session: AsyncSession, card_id: int, cause: str, notes: str | None, now: datetime) -> None:
    await session.execute(
        update(CardReview)
        .where(CardReview.card_id == card_id)
        .values(cause=cause, notes=notes, reviewed_at=now)
    )


async def cause_counts(session: AsyncSession, start: date, end: date) -> list[tuple[str, str, int]]:
    """(kind, confirmed cause, count) over cards of the period; pending reviews count under "pending"."""
    cause = func.coalesce(CardReview.cause, "pending")
    stmt = (
        select(CardReview.kind, cause, func.count())
        .join(TradeCard, TradeCard.id == CardReview.card_id)
        .where(TradeCard.trading_day >= start, TradeCard.trading_day <= end)
        .group_by(CardReview.kind, cause)
    )
    return [(k, c, int(n)) for k, c, n in (await session.execute(stmt)).all()]
