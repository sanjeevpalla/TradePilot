"""Metrics, kill switch and replays (HLD §9.1, §10.2; Spec v2 §14). Long work is queued: ``202`` + job id."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import (
    BaselinesReport,
    BreakdownsReport,
    EntryModesReport,
    GuardOut,
    LatencyReport,
    PerformanceReport,
    ReplayIn,
    ReplayOut,
    ResumeIn,
    StrategyStateOut,
    VetoValueOut,
)
from app.db.repos import metrics as repo
from app.intel.service import day_of
from app.learning.challenger import effective, ensure_version
from app.metrics import latency_report, service
from app.strategy.guard import system_pause

router = APIRouter(tags=["metrics"], dependencies=[Depends(require_user)])

MAX_DAYS = 400


class Range:
    def __init__(
        self,
        start: date | None = Query(None, description="Default: 90 days before end"),
        end: date | None = Query(None, description="Default: today (IST)"),
        replay_id: int | None = Query(None, description="A replay's results instead of live (paper) ones"),
        st: AppState = Depends(state),
    ):
        self.end = end or day_of(st.cfg, st.clock.now())
        self.start = start or self.end - timedelta(days=90)
        if self.start > self.end or (self.end - self.start).days > MAX_DAYS:
            raise HTTPException(422, f"start must be on or before end, at most {MAX_DAYS} days apart")
        self.replay_id = replay_id

    def args(self) -> tuple[date, date, int | None]:
        return self.start, self.end, self.replay_id

    def head(self) -> dict:
        return {"start": self.start, "end": self.end, "replay_id": self.replay_id}


@router.get("/metrics/performance", response_model=PerformanceReport)
async def performance(
    r: Range = Depends(), st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> PerformanceReport:
    """Expectancy, win rate, profit factor, drawdown after costs, by month, and the go-live gates."""
    return PerformanceReport(**r.head(), **await service.performance(session, st.cfg, *r.args()))


@router.get("/metrics/latency", response_model=LatencyReport)
async def latency(
    days: int | None = Query(None, ge=1, le=MAX_DAYS, description="Default: latency.report_days"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> LatencyReport:
    """Latency budget (HLD §10.0): processing stages p50 / p95 against their budgets, per source, source lag,
    the trader's chain to the entry fill with the move each segment cost, and the delay used for fills."""
    return LatencyReport(**await latency_report.report(session, st.cfg, st.clock.now(), days))


@router.get("/metrics/baselines", response_model=BaselinesReport)
async def baselines(
    r: Range = Depends(), st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> BaselinesReport:
    """Full system vs technical-only, sentiment-only, random and the alternative scorers, also by regime."""
    return BaselinesReport(**r.head(), **await service.baselines(session, st.cfg, *r.args()))


@router.get("/metrics/breakdowns", response_model=BreakdownsReport)
async def breakdowns(
    r: Range = Depends(), st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> BreakdownsReport:
    """Cards by regime, evidence grade, reaction state, conviction, setup and market bias."""
    return BreakdownsReport(**r.head(), groups=await service.breakdowns(session, st.cfg, *r.args()))


@router.get("/metrics/entry-modes", response_model=EntryModesReport)
async def entry_modes(
    r: Range = Depends(), st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> EntryModesReport:
    """Entry modes compared on the same plans: fills, runs caught, false entries and R after costs."""
    return EntryModesReport(**r.head(), **await service.entry_modes(session, st.cfg, *r.args()))


@router.get("/metrics/vetoes", response_model=list[VetoValueOut])
async def vetoes(
    r: Range = Depends(), st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> list[VetoValueOut]:
    """Per veto: distinct setups rejected and the theoretical R after costs of what it rejected."""
    return [VetoValueOut(**v) for v in await service.vetoes(session, st.cfg, *r.args())]


@router.get("/strategy/state", response_model=StrategyStateOut)
async def strategy_state(
    st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> StrategyStateOut:
    return StrategyStateOut(**await service.state(session, st.cfg))


@router.get("/strategy/guard", response_model=GuardOut)
async def strategy_guard(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> GuardOut:
    """Live system checks that pause new cards: Kite session, live feed, news sources, market bias."""
    g = await system_pause(session, st.redis, st.cfg, st.calendar, st.clock.now())
    return GuardOut(
        in_session=g.in_session, paused=g.reason is not None, reasons=g.reasons, checked_at=g.checked_at
    )


@router.post("/strategy/resume", response_model=StrategyStateOut)
async def resume(
    body: ResumeIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> StrategyStateOut:
    """Resume cards after a kill-switch pause, with a review note."""
    if await service.pause_reason(session) is None:
        raise HTTPException(409, "cards are not paused")
    out = await service.resume(session, st.cfg, body.note, st.clock.now())
    await session.commit()
    return StrategyStateOut(**out)


@router.post("/replays", status_code=202, response_model=ReplayOut)
async def queue_replay(body: ReplayIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)):
    """Queue a replay of past days; the worker runs it after the close. Poll ``GET /replays/{id}``."""
    end = body.end or body.start
    today = day_of(st.cfg, st.clock.now())
    if body.start > end or end > today or (end - body.start).days > MAX_DAYS:
        raise HTTPException(422, f"start <= end <= today, at most {MAX_DAYS} days")
    eff = await effective(session, st.cfg, st.loaded.version)  # replays run the current champion
    version = await ensure_version(session, st.loaded, eff.overrides)
    rp = await repo.add_replay(session, start_day=body.start, end_day=end, config_version=version,
                               note=body.note, status="queued", overrides=eff.overrides or None)  # fmt: skip
    await session.commit()
    await session.refresh(rp)
    out = ReplayOut.model_validate(rp, from_attributes=True)
    return JSONResponse(out.model_dump(mode="json") | {"job_id": rp.id}, status_code=202,
                        headers={"Location": f"/api/v1/replays/{rp.id}"})  # fmt: skip


@router.get("/replays", response_model=list[ReplayOut])
async def list_replays(session: AsyncSession = Depends(db)) -> list[ReplayOut]:
    return [ReplayOut.model_validate(r, from_attributes=True) for r in await repo.replays(session)]


@router.get("/replays/{replay_id}", response_model=ReplayOut)
async def get_replay(replay_id: int, session: AsyncSession = Depends(db)) -> ReplayOut:
    rp = await repo.get_replay(session, replay_id)
    if rp is None:
        raise HTTPException(404, f"replay {replay_id} not found")
    return ReplayOut.model_validate(rp, from_attributes=True)


@router.post("/replays/{replay_id}/cancel", response_model=ReplayOut)
async def cancel_replay(replay_id: int, session: AsyncSession = Depends(db)) -> ReplayOut:
    rp = await repo.get_replay(session, replay_id)
    if rp is None:
        raise HTTPException(404, f"replay {replay_id} not found")
    if rp.status not in ("queued", "running"):
        raise HTTPException(409, f"replay is {rp.status}")
    await repo.update_replay(session, replay_id, status="cancelled")
    await session.commit()
    await session.refresh(rp)
    return ReplayOut.model_validate(rp, from_attributes=True)
