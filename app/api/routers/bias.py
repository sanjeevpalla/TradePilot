"""Daily Market Bias (Spec v2 §7.6; HLD §5.3), point in time: ``as_of`` sees only runs made by then."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import BiasToday, MarketBiasOut
from app.db.repos import intel as repo
from app.intel.service import day_of

router = APIRouter(prefix="/bias", tags=["bias"], dependencies=[Depends(require_user)])


@router.get("/today", response_model=BiasToday)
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
