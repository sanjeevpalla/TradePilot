"""Delivery repository (milestone 7): card lifecycle events, counterfactuals, journal and broker fills."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import (
    BrokerTrade,
    Candidate,
    Candle,
    CardEvent,
    EventClusterVersion,
    Journal,
    TradeCard,
    Watchlist,
)
from app.db.repos.strategy import same_replay

FINAL = ("target", "sl", "break_even", "trail_stop", "expired", "missed", "cancelled", "force_exit")


async def fill_delays(session: AsyncSession) -> list[float]:
    """Seconds from a live card's sent time to the trader's entry fill, for every card taken (HLD §10.0)."""
    stmt = (
        select(TradeCard.sent_at, Journal.entry_fill_ts)
        .join(Journal, Journal.card_id == TradeCard.id)
        .where(
            TradeCard.replay_id.is_(None),
            TradeCard.sent_at.is_not(None),
            Journal.taken.is_(True),
            Journal.entry_fill_ts.is_not(None),
            Journal.source != "paper",  # a human's delay; paper fills are the tracker's
        )
    )
    return [(f - s).total_seconds() for s, f in (await session.execute(stmt)).all()]


async def open_cards(session: AsyncSession, day: date, replay_id: int | None = None) -> list[TradeCard]:
    stmt = select(TradeCard).where(
        TradeCard.trading_day == day,
        TradeCard.status.not_in(FINAL),
        same_replay(TradeCard.replay_id, replay_id),
    )
    return list((await session.scalars(stmt.order_by(TradeCard.approved_at))).all())


async def unsent_cards(session: AsyncSession, day: date) -> list[TradeCard]:
    stmt = select(TradeCard).where(
        TradeCard.trading_day == day, TradeCard.sent_at.is_(None), TradeCard.replay_id.is_(None)
    )
    return list((await session.scalars(stmt.order_by(TradeCard.approved_at))).all())


async def minute_bars(
    session: AsyncSession, symbol: str, start: datetime, t: datetime, delay_s: float
) -> list[Candle]:
    """Closed 1-minute candles that start at or after ``start`` and are usable by ``t`` (point in time)."""
    stmt = (
        select(Candle)
        .where(
            Candle.symbol == symbol,
            Candle.interval == "1m",
            Candle.ts >= ensure_utc(start),
            Candle.ts <= ensure_utc(t) - timedelta(seconds=60 + delay_s),
        )
        .order_by(Candle.ts)
    )
    return list((await session.scalars(stmt)).all())


async def add_events(
    session: AsyncSession, card_id: int, events: Sequence[tuple[datetime, str, float | None]]
) -> list[str]:
    """Insert lifecycle events once each; returns the statuses that are new."""
    new: list[str] = []
    for ts, status, price in events:
        stmt = (
            insert(CardEvent)
            .values(card_id=card_id, ts=ts, status=status, price=price)
            .on_conflict_do_nothing(constraint="uq_card_event_status")
            .returning(CardEvent.status)
        )
        if (await session.execute(stmt)).scalar() is not None:
            new.append(status)
    return new


async def card_events(session: AsyncSession, card_ids: Sequence[int]) -> list[CardEvent]:
    stmt = select(CardEvent).where(CardEvent.card_id.in_(list(card_ids))).order_by(CardEvent.ts, CardEvent.id)
    return list((await session.scalars(stmt)).all())


async def update_card(session: AsyncSession, card_id: int, **values: Any) -> None:
    await session.execute(update(TradeCard).where(TradeCard.id == card_id).values(**values))


async def untracked_candidates(
    session: AsyncSession, day: date, replay_id: int | None = None
) -> list[Candidate]:
    """Candidates of the day with a battle plan whose theoretical outcome is not priced yet."""
    stmt = select(Candidate).where(
        Candidate.trading_day == day,
        or_(func.jsonb_typeof(Candidate.plan) == "object", func.jsonb_typeof(Candidate.shadow) == "object"),
        Candidate.tracked_at.is_(None),
        same_replay(Candidate.replay_id, replay_id),
    )
    return list((await session.scalars(stmt.order_by(Candidate.symbol, Candidate.ts))).all())


async def priced_candidates_of(
    session: AsyncSession, day: date, replay_id: int | None = None
) -> list[Candidate]:
    """Candidates of the day already priced (theoretical outcome set)."""
    stmt = select(Candidate).where(
        Candidate.trading_day == day,
        Candidate.tracked_at.is_not(None),
        same_replay(Candidate.replay_id, replay_id),
    )
    return list((await session.scalars(stmt.order_by(Candidate.symbol, Candidate.ts))).all())


async def set_candidate_shadow(session: AsyncSession, cand_id: int, shadow: dict) -> None:
    await session.execute(update(Candidate).where(Candidate.id == cand_id).values(shadow=shadow))


async def set_candidate_outcome(
    session: AsyncSession, cand_id: int, outcome: str | None, r: float | None, at: datetime,
    shadow: dict | None = None,
) -> None:  # fmt: skip
    values: dict[str, Any] = {"theoretical_outcome": outcome, "theoretical_r": r, "tracked_at": at}
    if shadow is not None:
        values["shadow"] = shadow
    await session.execute(update(Candidate).where(Candidate.id == cand_id).values(**values))


async def headline(session: AsyncSession, cluster_id: int | None, version: int | None) -> str | None:
    if cluster_id is None:
        return None
    stmt = select(EventClusterVersion.headline).where(EventClusterVersion.cluster_id == cluster_id)
    if version is not None:
        stmt = stmt.where(EventClusterVersion.version == version)
    return await session.scalar(stmt.order_by(EventClusterVersion.version.desc()).limit(1))


# -- journal -----------------------------------------------------------------------------------------------


async def journal_for(session: AsyncSession, card_ids: Sequence[int]) -> dict[int, Journal]:
    rows = await session.scalars(select(Journal).where(Journal.card_id.in_(list(card_ids))))
    return {j.card_id: j for j in rows}


async def upsert_journal(session: AsyncSession, card_id: int, now: datetime, **values: Any) -> None:
    stmt = insert(Journal).values(card_id=card_id, updated_at=now, **values)
    stmt = stmt.on_conflict_do_update(index_elements=[Journal.card_id], set_={**values, "updated_at": now})
    await session.execute(stmt)


async def upsert_trades(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> int:
    """Store broker fills; a fill already stored keeps its card link."""
    n = 0
    for r in rows:
        stmt = insert(BrokerTrade).values(**r).on_conflict_do_nothing(index_elements=["broker", "trade_id"])
        n += (await session.execute(stmt)).rowcount or 0
    return n


async def trades(session: AsyncSession, day: date, *, unmatched: bool = False) -> list[BrokerTrade]:
    stmt = select(BrokerTrade).where(BrokerTrade.trading_day == day)
    if unmatched:
        stmt = stmt.where(BrokerTrade.match == "none")
    return list((await session.scalars(stmt.order_by(BrokerTrade.fill_ts))).all())


async def trades_for(session: AsyncSession, card_ids: Sequence[int]) -> list[BrokerTrade]:
    stmt = select(BrokerTrade).where(BrokerTrade.card_id.in_(list(card_ids))).order_by(BrokerTrade.fill_ts)
    return list((await session.scalars(stmt)).all())


async def link_trade(session: AsyncSession, broker: str, trade_id: str, card_id: int | None,
                     match: str) -> bool:  # fmt: skip
    res = await session.execute(
        update(BrokerTrade)
        .where(BrokerTrade.broker == broker, BrokerTrade.trade_id == trade_id)
        .values(card_id=card_id, match=match)
    )
    return bool(res.rowcount)


async def cards_between(session: AsyncSession, start: date, end: date) -> list[TradeCard]:
    stmt = select(TradeCard).where(
        TradeCard.trading_day >= start, TradeCard.trading_day <= end, TradeCard.replay_id.is_(None)
    )
    return list((await session.scalars(stmt.order_by(TradeCard.approved_at.desc()))).all())


async def trades_for_id(session: AsyncSession, broker: str, trade_id: str) -> list[BrokerTrade]:
    stmt = select(BrokerTrade).where(BrokerTrade.broker == broker, BrokerTrade.trade_id == trade_id)
    return list((await session.scalars(stmt)).all())


async def watchlist_for(session: AsyncSession, day: date) -> Watchlist | None:
    return await session.get(Watchlist, day)


async def save_watchlist(session: AsyncSession, row: dict[str, Any]) -> bool:
    """Store the day's watchlist once; False when the day already has one (another worker was first)."""
    stmt = insert(Watchlist).values(**row).on_conflict_do_nothing(index_elements=["trading_day"])
    res = await session.execute(stmt.returning(Watchlist.trading_day))
    return res.scalar() is not None
