"""Pre-market watchlist (HLD §7.1, §9.1): top stocks by |S| at 09:05 with the bias in force."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import WatchItemOut, WatchlistOut
from app.db.repos import delivery as repo
from app.delivery import watchlist as wl
from app.intel.service import day_of

router = APIRouter(tags=["watchlist"], dependencies=[Depends(require_user)])


@router.get("/watchlist/today", response_model=WatchlistOut)
async def watchlist_today(
    day: date | None = Query(None, description="Default: today (IST)"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> WatchlistOut:
    """The stored list once built; before that (or for a day without one), a preview point in time."""
    now = st.clock.now()
    d = day or day_of(st.cfg, now)
    row = await repo.watchlist_for(session, d)
    if row is not None:
        return WatchlistOut(
            trading_day=d, as_of=row.as_of, built=True, built_at=row.built_at, bias_label=row.bias_label,
            no_trade=row.no_trade, items=[WatchItemOut(**i) for i in row.items],
        )  # fmt: skip
    t = min(now, wl.as_of(st.cfg, d))
    items, bias = await wl.compute(session, st.cfg, st.calendar, d, t)
    label = bias.label if bias else None
    return WatchlistOut(
        trading_day=d, as_of=t, built=False, built_at=None, bias_label=label, no_trade=label == "risk_off",
        items=[WatchItemOut(**i.__dict__) for i in items],
    )  # fmt: skip
