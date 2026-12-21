"""Repository for metrics, replays and the kill switch (milestone 8)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Candidate, EventClusterVersion, NewsItem, Replay, StrategyState, TradeCard
from app.db.repos.strategy import same_replay


async def cards_range(
    session: AsyncSession, start: date, end: date, replay_id: int | None
) -> list[TradeCard]:
    """The range's cards that were trades by the rules (record-only cards are not: History shows them)."""
    stmt = select(TradeCard).where(
        TradeCard.trading_day >= start,
        TradeCard.trading_day <= end,
        same_replay(TradeCard.replay_id, replay_id),
        TradeCard.record_only.is_(None),
    )
    return list((await session.scalars(stmt.order_by(TradeCard.approved_at))).all())


async def pit_flags(session: AsyncSession, cards: list[TradeCard]) -> dict[int, list[str]]:
    """Per card, what its news version relies on (HLD §5.1.6, §10.2): ``pre_cutoff`` (the LLM may know how
    the event turned out) and ``backfill_assumed`` (its earliest report's time is assumed, not recorded)."""
    if not cards:
        return {}
    stmt = (
        select(Candidate.id, EventClusterVersion.pre_cutoff, EventClusterVersion.item_ids)
        .join(
            EventClusterVersion,
            (EventClusterVersion.cluster_id == Candidate.cluster_id)
            & (EventClusterVersion.version == Candidate.cluster_version),
        )
        .where(Candidate.id.in_([c.candidate_id for c in cards]))
    )
    versions = {cid: (pre, ids or []) for cid, pre, ids in (await session.execute(stmt)).all()}
    item_ids = {i for _, ids in versions.values() for i in ids}
    items = {}
    if item_ids:
        rows = await session.execute(
            select(NewsItem.id, NewsItem.published_at, NewsItem.ts_quality).where(NewsItem.id.in_(item_ids))
        )
        items = {i: (pub, q) for i, pub, q in rows.all()}
    out: dict[int, list[str]] = {}
    for c in cards:
        pre, ids = versions.get(c.candidate_id, (False, []))
        flags = ["pre_cutoff"] if pre else []
        known = [items[i] for i in ids if i in items]
        if known and min(known, key=lambda x: x[0])[1] == "backfill_assumed":
            flags.append("backfill_assumed")
        out[c.id] = flags
    return out


async def priced_candidates(
    session: AsyncSession, start: date, end: date, replay_id: int | None
) -> list[Candidate]:
    """Candidates whose outcomes are priced (after their day's 15:15 exit)."""
    stmt = select(Candidate).where(
        Candidate.trading_day >= start,
        Candidate.trading_day <= end,
        Candidate.tracked_at.is_not(None),
        same_replay(Candidate.replay_id, replay_id),
    )
    return list((await session.scalars(stmt.order_by(Candidate.ts, Candidate.id))).all())


async def closed_live_cards(session: AsyncSession) -> list[TradeCard]:
    stmt = select(TradeCard).where(
        TradeCard.replay_id.is_(None), TradeCard.closed_at.is_not(None), TradeCard.record_only.is_(None)
    )
    return list((await session.scalars(stmt.order_by(TradeCard.closed_at, TradeCard.id))).all())


# -- kill switch ------------------------------------------------------------------------------------------


async def strategy_state(session: AsyncSession) -> StrategyState | None:
    return await session.scalar(select(StrategyState).order_by(StrategyState.id.desc()).limit(1))


async def add_state(session: AsyncSession, **values: Any) -> StrategyState:
    row = StrategyState(**values)
    session.add(row)
    await session.flush()
    return row


# -- replays ----------------------------------------------------------------------------------------------


async def add_replay(session: AsyncSession, **values: Any) -> Replay:
    row = Replay(**values)
    session.add(row)
    await session.flush()
    return row


async def get_replay(session: AsyncSession, replay_id: int) -> Replay | None:
    return await session.get(Replay, replay_id)


async def replays(session: AsyncSession, limit: int = 50) -> list[Replay]:
    return list((await session.scalars(select(Replay).order_by(Replay.id.desc()).limit(limit))).all())


async def next_queued(session: AsyncSession) -> Replay | None:
    stmt = (
        select(Replay)
        .where(Replay.status == "queued")
        .order_by(Replay.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    return await session.scalar(stmt)


async def update_replay(session: AsyncSession, replay_id: int, **values: Any) -> None:
    await session.execute(update(Replay).where(Replay.id == replay_id).values(**values))


async def stale_running(session: AsyncSession, before: datetime) -> list[Replay]:
    stmt = select(Replay).where(Replay.status == "running", Replay.started_at < before)
    return list((await session.scalars(stmt)).all())
