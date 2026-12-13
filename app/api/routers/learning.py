"""Learning loop (HLD §10.3): card reviews waiting for the trader, confirmed causes, and their summary."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import CauseOut, ReviewOut, ReviewSummary, ReviewUpdate, TradeCardOut
from app.db.models import CardReview, TradeCard
from app.db.repos import learning as repo
from app.intel.service import day_of
from app.learning.reviews import CAUSES

router = APIRouter(tags=["learning"], dependencies=[Depends(require_user)])


def _causes(kind: str) -> list[CauseOut]:
    return [CauseOut(key=k, meaning=m, feeds=f) for k, (m, f) in CAUSES[kind].items()]


def _out(r: CardReview, c: TradeCard) -> ReviewOut:
    return ReviewOut(
        card=TradeCardOut.model_validate(c, from_attributes=True), kind=r.kind, outcome=r.outcome,
        theoretical_r=r.theoretical_r, facts=r.facts, suggested=r.suggested, llm_cause=r.llm_cause,
        llm_reason=r.llm_reason, llm_status=r.llm_status, cause=r.cause, notes=r.notes,
        created_at=r.created_at, reviewed_at=r.reviewed_at, causes=_causes(r.kind),
    )  # fmt: skip


@router.get("/reviews", response_model=list[ReviewOut])
async def list_reviews(
    status: str = Query("pending", pattern="^(pending|done|all)$"),
    start: date | None = None,
    end: date | None = None,
    limit: int = Query(100, ge=1, le=500),
    session: AsyncSession = Depends(db),
) -> list[ReviewOut]:
    return [_out(r, c) for r, c in await repo.reviews(session, status, start, end, limit)]


@router.put("/reviews/{card_id}", response_model=ReviewOut)
async def confirm_review(
    card_id: int, body: ReviewUpdate, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> ReviewOut:
    r = await repo.get_review(session, card_id)
    if r is None:
        raise HTTPException(404, "no review for this card yet")
    if body.cause not in CAUSES[r.kind]:
        raise HTTPException(422, f"cause must be one of {', '.join(CAUSES[r.kind])} for a {r.kind}")
    notes = (body.notes or "").strip() or None
    await repo.confirm(session, card_id, body.cause, notes, st.clock.now())
    await session.commit()
    await session.refresh(r)
    c = await session.get(TradeCard, card_id)
    assert c is not None
    return _out(r, c)


@router.get("/reviews/summary", response_model=ReviewSummary)
async def review_summary(
    start: date | None = Query(None, description="Default: 90 days before end"),
    end: date | None = Query(None, description="Default: today (IST)"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> ReviewSummary:
    e = end or day_of(st.cfg, st.clock.now())
    s = start or e - timedelta(days=90)
    out: dict[str, dict[str, int]] = {"loss": {}, "win": {}}
    pending = 0
    for kind, cause, n in await repo.cause_counts(session, s, e):
        if cause == "pending":
            pending += n
        else:
            out[kind][cause] = n
    return ReviewSummary(start=s, end=e, pending=pending, loss=out["loss"], win=out["win"],
                         causes={k: _causes(k) for k in CAUSES})  # fmt: skip
