"""Sentiment S per ticker (Spec v2 §7.4; HLD §5.3), point-in-time: ``as_of`` reads only what was available."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import SentimentContribution, SentimentPage, TickerSentimentOut
from app.research import service as research

router = APIRouter(prefix="/sentiment", tags=["sentiment"], dependencies=[Depends(require_user)])


@router.get("", response_model=SentimentPage)
async def sentiment(
    as_of: datetime | None = Query(None, description="Default: now. Naive times are UTC."),
    symbol: str | None = Query(None, max_length=32),
    min_abs: float = Query(0.0, ge=0, le=1, description="Only tickers with |S| at least this"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> SentimentPage:
    now = st.clock.now()
    t = as_of or now
    if t.tzinfo is None:
        t = t.replace(tzinfo=now.tzinfo)
    sym = symbol.upper() if symbol else None
    out = await research.sentiment_as_of(session, st.cfg, st.calendar, t, symbol=sym)
    items = [
        TickerSentimentOut(
            symbol=ts.symbol,
            s=ts.s,
            evidence_grade=ts.strongest.evidence_grade if ts.strongest else None,
            contributions=[SentimentContribution(**c.__dict__) for c in ts.contributions],
        )
        for ts in sorted(out.values(), key=lambda x: (-abs(x.s), x.symbol))
        if abs(ts.s) >= min_abs and ts.s != 0
    ]
    return SentimentPage(as_of=t, items=items)
