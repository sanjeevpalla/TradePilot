"""Learning loop (HLD §10.3): card reviews; champion and challenger proposals, decisions and rollback;
the walk-forward re-fit."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import (
    CauseOut,
    ChallengerRunOut,
    DecisionIn,
    LearnableOut,
    LearnedConfigOut,
    ModelVersionOut,
    ProposalIn,
    ProposalOut,
    RestoreIn,
    ReviewOut,
    ReviewSummary,
    ReviewUpdate,
    TradeCardOut,
)
from app.db.models import CardReview, ModelVersion, TradeCard
from app.db.repos import learning as repo
from app.intel.service import day_of
from app.learning import challenger as ch
from app.learning import overrides as ov
from app.learning.reviews import CAUSES
from app.learning.service import last_refit, run_refit, save_refit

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


# -- champion and challenger -------------------------------------------------------------------------------


def _mv(m: ModelVersion) -> ModelVersionOut:
    return ModelVersionOut.model_validate(m, from_attributes=True)


async def _proposals(session: AsyncSession, models: list[ModelVersion]) -> list[ProposalOut]:
    latest: dict[int, ChallengerRunOut] = {}
    for r in await repo.runs_for(session, [m.id for m in models]):
        latest.setdefault(r.challenger_id, ChallengerRunOut.model_validate(r, from_attributes=True))
    return [ProposalOut(model=_mv(m), run=latest.get(m.id)) for m in models]


@router.get("/config/learned", response_model=LearnedConfigOut)
async def learned_config(
    st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> LearnedConfigOut:
    """What the pipeline runs with: the config file plus the approved champion's overrides."""
    eff = await ch.effective(session, st.cfg, st.loaded.version)
    champ = await repo.champion(session)
    base, now = ov.current(st.cfg), ov.current(eff.cfg)
    rows = [LearnableOut(key=k, min=lo, max=hi, meaning=m, base=base[k], value=now[k])
            for k, (lo, hi, m) in ov.LEARNABLE.items()]  # fmt: skip
    return LearnedConfigOut(base_version=st.loaded.version, effective_version=eff.version,
                            champion=_mv(champ) if champ else None, learnable=rows)  # fmt: skip


@router.get("/proposals", response_model=list[ProposalOut])
async def proposals(
    status: str = Query("challenger", pattern="^(challenger|all)$"), session: AsyncSession = Depends(db)
) -> list[ProposalOut]:
    """Challengers with their paired-replay results (``all``: every version, newest first)."""
    statuses = ("challenger",) if status == "challenger" else None
    return await _proposals(session, await repo.models(session, statuses))


@router.post("/proposals", status_code=202, response_model=ProposalOut)
async def create_proposal(
    body: ProposalIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> ProposalOut:
    """A manual challenger: the champion plus ``changes``, replayed next to it after the close."""
    today = day_of(st.cfg, st.clock.now())
    try:
        if body.start is None:
            start, end = ch.default_period(st.calendar, today, st.cfg.learning.challenger.default_days)
        else:
            start, end = body.start, body.end or body.start
        if start > end or end >= today or (end - start).days > 366:
            raise ch.ProposalError("start <= end < today, at most a year apart")
        mv, _ = await ch.propose(session, st.loaded, body.changes, body.reason, "manual", start, end)
    except ch.ProposalError as e:
        raise HTTPException(422, str(e)) from e
    await session.commit()
    return (await _proposals(session, [mv]))[0]


async def _decide(session: AsyncSession, fn) -> ProposalOut:
    try:
        mv = await fn()
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ch.ProposalError as e:
        raise HTTPException(409, str(e)) from e
    await session.commit()
    await session.refresh(mv)
    return (await _proposals(session, [mv]))[0]


@router.post("/proposals/{model_id}/approve", response_model=ProposalOut)
async def approve(
    model_id: int, body: DecisionIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> ProposalOut:
    """Promote an eligible challenger: it becomes the champion at the next pipeline run."""
    return await _decide(session, lambda: ch.approve(session, st.loaded, model_id, body.note, st.clock.now()))


@router.post("/proposals/{model_id}/reject", response_model=ProposalOut)
async def reject(
    model_id: int, body: DecisionIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> ProposalOut:
    return await _decide(session, lambda: ch.reject(session, model_id, body.note, st.clock.now()))


@router.post("/config/restore", response_model=LearnedConfigOut)
async def restore(
    body: RestoreIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> LearnedConfigOut:
    """Roll back to a former champion, or to the config file as is."""
    try:
        await ch.restore(session, st.loaded, body.model_version_id, body.note, st.clock.now())
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ch.ProposalError as e:
        raise HTTPException(409, str(e)) from e
    await session.commit()
    return await learned_config(st, session)


@router.get("/refit")
async def refit_report(st: AppState = Depends(state)) -> dict:
    """The last walk-forward re-fit report (quarterly, after the close), or {} before the first."""
    return await last_refit(st.redis) or {}


@router.post("/refit")
async def refit_now(force: bool = False, st: AppState = Depends(state)) -> dict:
    """Run the walk-forward re-fit now. ``force`` skips the minimum-cards gate (the report says so)."""
    report = await run_refit(st.sessions, st.loaded, st.clock.now(), force=force) | {"forced": force}
    await save_refit(st.redis, report)
    return report
