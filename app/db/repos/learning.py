"""Repositories for the learning loop (HLD §10.3): card reviews."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CardReview, ChallengerRun, ModelVersion, TradeCard

REVIEWED = ("target", "sl", "break_even", "trail_stop", "force_exit")  # entered and closed


async def unreviewed_cards(session: AsyncSession, limit: int) -> list[TradeCard]:
    """Live cards that were entered and have closed, with no review yet, oldest first (not record-only)."""
    stmt = (
        select(TradeCard)
        .outerjoin(CardReview, CardReview.card_id == TradeCard.id)
        .where(
            CardReview.card_id.is_(None),
            TradeCard.replay_id.is_(None),
            TradeCard.record_only.is_(None),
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


# -- champion and challenger -------------------------------------------------------------------------------


async def champion(session: AsyncSession, kind: str = "config") -> ModelVersion | None:
    stmt = select(ModelVersion).where(ModelVersion.kind == kind, ModelVersion.status == "champion")
    return await session.scalar(stmt)


async def add_model(session: AsyncSession, **values: Any) -> ModelVersion:
    row = ModelVersion(**values)
    session.add(row)
    await session.flush()
    return row


async def models(
    session: AsyncSession, statuses: tuple[str, ...] | None = None, limit: int = 100
) -> list[ModelVersion]:
    stmt = select(ModelVersion)
    if statuses:
        stmt = stmt.where(ModelVersion.status.in_(statuses))
    return list((await session.scalars(stmt.order_by(ModelVersion.id.desc()).limit(limit))).all())


async def add_run(session: AsyncSession, **values: Any) -> ChallengerRun:
    row = ChallengerRun(**values)
    session.add(row)
    await session.flush()
    return row


async def runs_for(session: AsyncSession, challenger_ids: list[int]) -> list[ChallengerRun]:
    if not challenger_ids:
        return []
    stmt = select(ChallengerRun).where(ChallengerRun.challenger_id.in_(challenger_ids))
    return list((await session.scalars(stmt.order_by(ChallengerRun.id.desc()))).all())


async def running_runs(session: AsyncSession) -> list[ChallengerRun]:
    stmt = select(ChallengerRun).where(ChallengerRun.status == "running").order_by(ChallengerRun.id)
    return list((await session.scalars(stmt)).all())


async def latest_run(session: AsyncSession, challenger_id: int) -> ChallengerRun | None:
    stmt = select(ChallengerRun).where(ChallengerRun.challenger_id == challenger_id)
    return await session.scalar(stmt.order_by(ChallengerRun.id.desc()).limit(1))
