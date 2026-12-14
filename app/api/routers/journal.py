"""Journal (Spec v2 §13; HLD §5.6): Taken / Skipped, notes, and Kite fills matched to cards (read-only)."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import (
    BrokerTradeOut,
    CardEventOut,
    JournalEntry,
    JournalOut,
    JournalUpdate,
    TradeCardOut,
    TradeLink,
)
from app.db.models import TradeCard
from app.db.repos import delivery as repo
from app.delivery.journal import rebuild_journal
from app.intel.service import day_of

router = APIRouter(tags=["journal"], dependencies=[Depends(require_user)])


async def _entries(session: AsyncSession, cards: list[TradeCard]) -> list[JournalEntry]:
    ids = [c.id for c in cards]
    events: dict[int, list] = {}
    for e in await repo.card_events(session, ids):
        events.setdefault(e.card_id, []).append(CardEventOut.model_validate(e, from_attributes=True))
    fills: dict[int, list] = {}
    for f in await repo.trades_for(session, ids):
        fills.setdefault(f.card_id or 0, []).append(BrokerTradeOut.model_validate(f, from_attributes=True))
    jr = await repo.journal_for(session, ids)
    return [
        JournalEntry(
            card=TradeCardOut.model_validate(c, from_attributes=True),
            events=events.get(c.id, []),
            journal=JournalOut.model_validate(jr[c.id], from_attributes=True) if c.id in jr else None,
            fills=fills.get(c.id, []),
        )
        for c in cards
    ]


@router.get("/journal", response_model=list[JournalEntry])
async def journal(
    start: date | None = Query(None, description="Default: 30 days before end"),
    end: date | None = Query(None, description="Default: today (IST)"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> list[JournalEntry]:
    e = end or day_of(st.cfg, st.clock.now())
    s = start or e - timedelta(days=30)
    if s > e or (e - s).days > 366:
        raise HTTPException(422, "start must be on or before end, at most a year apart")
    return await _entries(session, await repo.cards_between(session, s, e))


@router.get("/cards/{card_id}/journal", response_model=JournalEntry)
async def card_journal(card_id: int, session: AsyncSession = Depends(db)) -> JournalEntry:
    c = await session.get(TradeCard, card_id)
    if c is None:
        raise HTTPException(404, f"card {card_id} not found")
    return (await _entries(session, [c]))[0]


@router.put("/cards/{card_id}/journal", response_model=JournalEntry)
async def update_journal(
    card_id: int, body: JournalUpdate, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> JournalEntry:
    """Mark a card Taken / Skipped and keep notes; fills from Kite are kept as they are."""
    c = await session.get(TradeCard, card_id)
    if c is None:
        raise HTTPException(404, f"card {card_id} not found")
    values = body.model_dump(exclude_unset=True)
    if "taken" in values:
        row = (await repo.journal_for(session, [card_id])).get(card_id)
        if row is not None and row.source == "paper":
            values["source"] = "manual"  # the trader's Taken / Skipped wins; paper stops writing this card
    if values:
        await repo.upsert_journal(session, card_id, st.clock.now(), **values)
        await session.commit()
    return (await _entries(session, [c]))[0]


@router.get("/journal/trades", response_model=list[BrokerTradeOut])
async def trades(
    day: date | None = Query(None, description="Default: today (IST)"),
    unmatched: bool = Query(False),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> list[BrokerTradeOut]:
    d = day or day_of(st.cfg, st.clock.now())
    rows = await repo.trades(session, d, unmatched=unmatched)
    return [BrokerTradeOut.model_validate(t, from_attributes=True) for t in rows]


@router.post("/journal/trades/{broker}/{trade_id}/link", response_model=list[BrokerTradeOut])
async def link(
    broker: str, trade_id: str, body: TradeLink, st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> list[BrokerTradeOut]:  # fmt: skip
    """Link a fill to a card by hand, or mark it as a manual trade (``card_id`` null)."""
    old = next((t for t in await repo.trades_for_id(session, broker, trade_id)), None)
    if old is None:
        raise HTTPException(404, "trade not found")
    card = None
    if body.card_id is not None:
        card = await session.get(TradeCard, body.card_id)
        if card is None:
            raise HTTPException(404, f"card {body.card_id} not found")
    before = old.card_id
    await repo.link_trade(session, broker, trade_id, body.card_id, "manual" if card else "ignored")
    now = st.clock.now()
    touched = [c for c in [card, await session.get(TradeCard, before) if before else None] if c]
    await rebuild_journal(session, touched, now, clear_empty=True)
    await session.commit()
    rows = await repo.trades(session, old.trading_day)
    return [BrokerTradeOut.model_validate(t, from_attributes=True) for t in rows]
