from __future__ import annotations

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import CandleOut, InstrumentOut
from app.core.clock import IST
from app.ingest import service as ingest

router = APIRouter(prefix="/market", tags=["market"], dependencies=[Depends(require_user)])

# Default look-back per interval, sized for a readable chart.
_DEFAULT_DAYS = {"1m": 2, "5m": 7, "15m": 20, "1d": 400}


@router.get("/universe", response_model=list[InstrumentOut])
async def universe(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> list[InstrumentOut]:
    # The universe is built for the coming session, so on a weekend or holiday show the next one.
    day = st.clock.now().astimezone(IST).date()
    for _ in range(10):
        if st.calendar.is_trading_day(day):
            break
        day += timedelta(days=1)
    return [InstrumentOut(**r) for r in await ingest.universe(session, st.redis, day)]


@router.get("/candles/{symbol}", response_model=list[CandleOut])
async def candles(
    symbol: str,
    interval: Literal["1m", "5m", "15m", "1d"] = "5m",
    days: int | None = Query(None, ge=1, le=3650),
    limit: int = Query(2000, ge=1, le=10000),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> list[CandleOut]:
    rows = await ingest.candles(
        session, symbol, interval, days or _DEFAULT_DAYS[interval], st.clock.now(), limit
    )
    return [
        CandleOut(ts=r.ts, o=r.o, h=r.h, l=r.l, c=r.c, volume=r.volume, oi=r.oi, source=r.source)
        for r in rows
    ]
