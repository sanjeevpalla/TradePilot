"""Trade Cards, candidates and pipeline runs (Spec v2 §11; HLD §5.4-5.6)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import CandidateOut, CardDebrief, CardsToday, PipelineRunOut, TradeCardOut
from app.db.repos import strategy as repo
from app.delivery.debrief import card_debrief
from app.intel.service import day_of

router = APIRouter(tags=["cards"], dependencies=[Depends(require_user)])


@router.get("/cards", response_model=CardsToday)
async def cards(
    day: date | None = Query(None, description="Default: today (IST)"),
    replay_id: int | None = Query(None, description="A replay's cards instead of live ones"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> CardsToday:
    now = st.clock.now()
    d = day or day_of(st.cfg, now)
    rows = await repo.cards_as_of(session, d, now, replay_id)
    return CardsToday(
        trading_day=d, cards=[TradeCardOut.model_validate(c, from_attributes=True) for c in rows]
    )


@router.get("/cards/{card_id}", response_model=TradeCardOut)
async def card(card_id: int, session: AsyncSession = Depends(db)) -> TradeCardOut:
    c = await repo.get_card(session, card_id)
    if c is None:
        raise HTTPException(404, f"card {card_id} not found")
    return TradeCardOut.model_validate(c, from_attributes=True)


@router.get("/cards/{card_id}/debrief", response_model=CardDebrief)
async def debrief(
    card_id: int, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> CardDebrief:
    """Why the card was issued, what it planned, what happened and what the rest of the day did; built once
    the market has closed for the card's day."""
    d = await card_debrief(session, st.cfg, card_id, st.clock.now())
    if d is None:
        raise HTTPException(404, f"card {card_id} not found")
    return CardDebrief(**asdict(d))


@router.post("/cards/{card_id}/seen", response_model=TradeCardOut)
async def seen(
    card_id: int, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> TradeCardOut:
    """When the trader first saw the card (latency, HLD §10.0); only the first call counts."""
    c = await repo.get_card(session, card_id)
    if c is None:
        raise HTTPException(404, f"card {card_id} not found")
    await repo.mark_seen(session, card_id, st.clock.now())
    await session.commit()
    await session.refresh(c)
    return TradeCardOut.model_validate(c, from_attributes=True)


@router.get("/candidates", response_model=list[CandidateOut])
async def candidates(
    day: date | None = Query(None, description="Default: today (IST)"),
    status: str | None = Query(None, pattern="^(card|vetoed|not_selected|no_technicals|excluded)$"),
    symbol: str | None = Query(None, max_length=32),
    limit: int = Query(300, ge=1, le=2000),
    replay_id: int | None = Query(None),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> list[CandidateOut]:
    """Every evaluated candidate, newest run first, with the reason it stopped and every veto result."""
    d = day or day_of(st.cfg, st.clock.now())
    rows = await repo.candidates(
        session, d, status=status, symbol=symbol.upper() if symbol else None, limit=limit, replay_id=replay_id
    )
    return [CandidateOut.model_validate(c, from_attributes=True) for c in rows]


@router.get("/pipeline/runs", response_model=list[PipelineRunOut])
async def runs(
    day: date | None = Query(None, description="Default: today (IST)"),
    replay_id: int | None = Query(None),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> list[PipelineRunOut]:
    d = day or day_of(st.cfg, st.clock.now())
    rows = await repo.runs(session, d, replay_id=replay_id)
    return [PipelineRunOut.model_validate(r, from_attributes=True) for r in rows]
