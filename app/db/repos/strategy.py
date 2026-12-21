"""Repository for the strategy layer: pipeline runs, candidates, trade cards and the inputs only it reads."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import (
    Candidate,
    Candle,
    CorporateAction,
    CorporateEvent,
    Instrument,
    Journal,
    PipelineRun,
    TradeCard,
    Universe,
)

CLOSED_LOSS = ("sl",)


def same_replay(col, replay_id: int | None):
    """Live rows have no replay id; a replay reads only its own rows."""
    return col.is_(None) if replay_id is None else col == replay_id


async def add_run(session: AsyncSession, **values: Any) -> PipelineRun:
    row = PipelineRun(**values)
    session.add(row)
    await session.flush()
    return row


async def finish_run(session: AsyncSession, run_id: int, **values: Any) -> None:
    await session.execute(update(PipelineRun).where(PipelineRun.id == run_id).values(**values))


async def add_candidate(session: AsyncSession, **values: Any) -> Candidate:
    row = Candidate(**values)
    session.add(row)
    await session.flush()
    return row


async def add_card(session: AsyncSession, **values: Any) -> TradeCard:
    row = TradeCard(**values)
    session.add(row)
    await session.flush()
    return row


async def cards_as_of(
    session: AsyncSession, day: date, t: datetime, replay_id: int | None = None
) -> list[TradeCard]:
    """The day's cards approved by ``t`` (live, or of one replay)."""
    stmt = (
        select(TradeCard)
        .where(
            TradeCard.trading_day == day,
            TradeCard.approved_at <= ensure_utc(t),
            same_replay(TradeCard.replay_id, replay_id),
        )
        .order_by(TradeCard.approved_at)
    )
    return list((await session.scalars(stmt)).all())


async def taken_count(session: AsyncSession, day: date, t: datetime, replay_id: int | None = None) -> int:
    """Trades taken by ``t``: live, the day's cards with an entry fill in the journal (Kite or manual);
    a replay has no journal, so its cards whose entry triggered."""
    if replay_id is None:
        stmt = (
            select(func.count())
            .select_from(Journal)
            .join(TradeCard, TradeCard.id == Journal.card_id)
            .where(
                TradeCard.trading_day == day,
                TradeCard.replay_id.is_(None),
                Journal.entry_fill_ts.is_not(None),
                Journal.entry_fill_ts <= ensure_utc(t),
            )
        )
    else:
        stmt = select(func.count()).where(
            TradeCard.trading_day == day,
            TradeCard.replay_id == replay_id,
            TradeCard.record_only.is_(None),  # never a trade
            TradeCard.triggered_at.is_not(None),
            TradeCard.triggered_at <= ensure_utc(t),
        )
    return int(await session.scalar(stmt) or 0)


async def entry_times(
    session: AsyncSession, day: date, t: datetime, replay_id: int | None = None
) -> dict[int, datetime]:
    """Card id -> entry time of the trades counted by ``taken_count`` (the same rule), by ``t``."""
    t = ensure_utc(t)
    if replay_id is None:
        stmt = (
            select(Journal.card_id, Journal.entry_fill_ts)
            .join(TradeCard, TradeCard.id == Journal.card_id)
            .where(
                TradeCard.trading_day == day,
                TradeCard.replay_id.is_(None),
                Journal.entry_fill_ts.is_not(None),
                Journal.entry_fill_ts <= t,
            )
        )
    else:
        stmt = select(TradeCard.id, TradeCard.triggered_at).where(
            TradeCard.trading_day == day,
            TradeCard.replay_id == replay_id,
            TradeCard.record_only.is_(None),  # never a trade
            TradeCard.triggered_at.is_not(None),
            TradeCard.triggered_at <= t,
        )
    return {int(cid): ts for cid, ts in (await session.execute(stmt)).all()}


async def deployed_value(
    session: AsyncSession, day: date, t: datetime, replay_id: int | None = None
) -> float:
    """Rs of position value in the day's open trades at ``t`` (capital pool). Live: journal entry fills not
    yet exited (entry qty less exits by ``t``, at the entry fill); a replay: cards triggered and not closed,
    at the worst entry."""
    t = ensure_utc(t)
    if replay_id is None:
        rows = await session.execute(
            select(
                Journal.entry_qty,
                Journal.entry_fill,
                Journal.exit_qty,
                Journal.exit_fill_ts,
                TradeCard.qty,
                TradeCard.entry_high,
            )  # fmt: skip
            .join(TradeCard, TradeCard.id == Journal.card_id)
            .where(
                TradeCard.trading_day == day,
                TradeCard.replay_id.is_(None),
                Journal.entry_fill_ts.is_not(None),
                Journal.entry_fill_ts <= t,
            )
        )
        total = 0.0
        for eq, ef, xq, xts, qty, hi in rows:
            held = (eq or qty) - (xq or 0 if xts is not None and xts <= t else 0)
            total += max(held, 0) * (ef or hi)
        return round(total, 2)
    rows = await session.execute(
        select(TradeCard.qty, TradeCard.direction, TradeCard.entry_low, TradeCard.entry_high).where(
            TradeCard.trading_day == day,
            TradeCard.replay_id == replay_id,
            TradeCard.record_only.is_(None),  # never a trade
            TradeCard.triggered_at.is_not(None),
            TradeCard.triggered_at <= t,
            (TradeCard.closed_at.is_(None)) | (TradeCard.closed_at > t),
        )
    )
    return round(sum(q * (hi if d > 0 else lo) for q, d, lo, hi in rows), 2)


async def universe_map(session: AsyncSession, day: date) -> dict[str, Universe]:
    """The universe of the latest date on or before ``day`` (point in time)."""
    last = await session.scalar(select(func.max(Universe.date)).where(Universe.date <= day))
    if last is None:
        return {}
    rows = await session.scalars(select(Universe).where(Universe.date == last))
    return {u.symbol: u for u in rows}


async def ticks(session: AsyncSession, symbols: Sequence[str]) -> dict[str, float]:
    rows = await session.execute(
        select(Instrument.symbol, Instrument.tick_size).where(Instrument.symbol.in_(list(symbols)))
    )
    return {r[0]: r[1] for r in rows if r[1]}


async def results_today(session: AsyncSession, symbols: Sequence[str], day: date, t: datetime) -> set[str]:
    """Stocks with results (or a results board meeting) dated today and known by ``t``."""
    stmt = select(CorporateEvent.symbol).where(
        CorporateEvent.symbol.in_(list(symbols)),
        CorporateEvent.event_date == day,
        CorporateEvent.event_type.in_(["results", "board_meeting"]),
        CorporateEvent.purpose.ilike("%result%"),
        CorporateEvent.first_seen_at <= ensure_utc(t),
    )
    return set((await session.scalars(stmt)).all())


async def ex_today(session: AsyncSession, symbols: Sequence[str], day: date, t: datetime) -> set[str]:
    """Stocks with a corporate action going ex today, known by ``t``: a big opening gap is explained."""
    stmt = select(CorporateAction.symbol).where(
        CorporateAction.symbol.in_(list(symbols)),
        CorporateAction.ex_date == day,
        CorporateAction.first_seen_at <= ensure_utc(t),
    )
    return set((await session.scalars(stmt)).all())


async def recent_runs(session: AsyncSession, n: int) -> list[PipelineRun]:
    """The last ``n`` live pipeline runs that finished (done or failed), newest first."""
    stmt = (
        select(PipelineRun)
        .where(PipelineRun.replay_id.is_(None), PipelineRun.status.in_(["done", "failed"]))
        .order_by(PipelineRun.id.desc())
        .limit(n)
    )
    return list((await session.scalars(stmt)).all())


async def excluded_today(session: AsyncSession, day: date) -> dict[str, str]:
    """Live candidates excluded today (unexplained gap): symbol -> reason."""
    stmt = select(Candidate.symbol, Candidate.reason).where(
        Candidate.trading_day == day, Candidate.status == "excluded", Candidate.replay_id.is_(None)
    )
    return {sym: reason for sym, reason in (await session.execute(stmt)).all()}


async def avg_5m_value(
    session: AsyncSession, symbols: Sequence[str], t: datetime, days: int, delay_s: float
) -> dict[str, float]:
    """Average traded value (close x volume) of a 5-minute candle over the last ``days`` days, closed by t."""
    cutoff = ensure_utc(t) - timedelta(seconds=300 + delay_s)
    stmt = (
        select(Candle.symbol, func.avg(Candle.c * Candle.volume))
        .where(
            Candle.symbol.in_(list(symbols)),
            Candle.interval == "5m",
            Candle.ts <= cutoff,
            Candle.ts >= cutoff - timedelta(days=days * 7 / 5 + 2),
        )
        .group_by(Candle.symbol)
    )
    return {r[0]: float(r[1]) for r in (await session.execute(stmt)).all() if r[1]}


async def runs(
    session: AsyncSession, day: date, limit: int = 200, replay_id: int | None = None
) -> list[PipelineRun]:
    stmt = (
        select(PipelineRun)
        .where(PipelineRun.trading_day == day, same_replay(PipelineRun.replay_id, replay_id))
        .order_by(PipelineRun.ts.desc())
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


async def candidates(
    session: AsyncSession,
    day: date,
    *,
    status: str | None = None,
    symbol: str | None = None,
    limit: int = 500,
    replay_id: int | None = None,
) -> list[Candidate]:
    stmt = select(Candidate).where(Candidate.trading_day == day, same_replay(Candidate.replay_id, replay_id))
    if status:
        stmt = stmt.where(Candidate.status == status)
    if symbol:
        stmt = stmt.where(Candidate.symbol == symbol)
    return list((await session.scalars(stmt.order_by(Candidate.ts.desc(), Candidate.id).limit(limit))).all())


async def get_card(session: AsyncSession, card_id: int) -> TradeCard | None:
    return await session.get(TradeCard, card_id)


async def mark_seen(session: AsyncSession, card_id: int, at: datetime) -> bool:
    res = await session.execute(
        update(TradeCard).where(TradeCard.id == card_id, TradeCard.seen_at.is_(None)).values(seen_at=at)
    )
    return bool(res.rowcount)
