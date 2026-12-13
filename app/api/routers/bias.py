"""Daily Market Bias (Spec v2 §7.6) and market regime (HLD §5.3.3), point in time at ``as_of``."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import BiasToday, MarketBiasOut, RegimeOut
from app.db.repos import intel as repo
from app.intel.regime import regime_as_of
from app.intel.service import day_of

router = APIRouter(tags=["bias"], dependencies=[Depends(require_user)])


@router.get("/bias/today", response_model=BiasToday)
async def bias_today(
    as_of: datetime | None = Query(None, description="Default: now. Naive times are UTC."),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> BiasToday:
    now = st.clock.now()
    t = as_of or now
    if t.tzinfo is None:
        t = t.replace(tzinfo=now.tzinfo)
    day = day_of(st.cfg, t)
    runs = [r for r in await repo.bias_runs(session, day) if r.ts <= t]
    out = [MarketBiasOut.model_validate(r, from_attributes=True) for r in runs]
    return BiasToday(trading_day=day, as_of=t, latest=out[-1] if out else None, runs=out)


@router.get("/regime", response_model=RegimeOut)
async def regime(
    as_of: datetime | None = Query(None, description="Default: now. Naive times are UTC."),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> RegimeOut:
    """Market regime label (HLD §5.3.3) at ``as_of``."""
    now = st.clock.now()
    t = as_of or now
    if t.tzinfo is None:
        t = t.replace(tzinfo=now.tzinfo)
    return RegimeOut(**asdict(await regime_as_of(session, st.cfg, t)))
