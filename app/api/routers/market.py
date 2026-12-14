from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import CandleOut, InstrumentOut, TechnicalsOut
from app.core.clock import IST
from app.ingest import service as ingest
from app.quant import service as quant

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
        session, symbol, interval, days or _DEFAULT_DAYS[interval], st.clock.now(), limit, st.redis, st.cfg
    )
    return [
        CandleOut(ts=r.ts, o=r.o, h=r.h, l=r.l, c=r.c, volume=r.volume, oi=r.oi, source=r.source)
        for r in rows
    ]


@router.get("/technicals/{symbol}", response_model=TechnicalsOut)
async def technicals(
    symbol: str,
    as_of: datetime | None = Query(None, description="Default: now. Naive times are UTC."),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> TechnicalsOut:
    """Indicators and T from the 5-minute candles closed by ``as_of`` (404 before the first close)."""
    now = st.clock.now()
    t = as_of or now
    if t.tzinfo is None:
        t = t.replace(tzinfo=now.tzinfo)
    tech = await quant.technicals_as_of(session, st.cfg, symbol.upper(), t)
    if tech is None:
        raise HTTPException(404, "no 5-minute candle closed yet in that session")
    d = asdict(tech)
    sc = d.pop("score")
    return TechnicalsOut(**d, t=sc["t"], components=sc["components"], missing=sc["missing"])
