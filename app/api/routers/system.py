from __future__ import annotations

import time
from dataclasses import asdict

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import BrokerSessionStatus, Coverage, FeedStatus, Health, SourceHealth
from app.ingest import service as ingest

router = APIRouter(tags=["system"], dependencies=[Depends(require_user)])

_COVERAGE_TTL_S = 600  # counting candles is a full scan; cache it
_coverage_cache: tuple[float, Coverage] | None = None


@router.get("/health", response_model=Health)
async def health(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> Health:
    now = st.clock.now()
    trading = st.calendar.is_trading_now(now)
    stats = {r[0]: r for r in await ingest.recording_stats(session, now)}
    sources = []
    for h in await ingest.source_health(st.redis, st.cfg):
        r = stats.get(h["name"])
        sources.append(
            SourceHealth(
                **h,
                total_items=r[2] if r else 0,
                items_today=r[3] if r else 0,
                last_fetched_at=r[4] if r else None,
            )
        )
    brokers = [
        BrokerSessionStatus(
            **asdict(await ingest.broker_status(session, b, now)),
            configured=ingest.broker_configured(st.settings, b),
        )
        for b in ("kite", "fyers")
    ]
    feed = FeedStatus(**await ingest.feed_status(st.redis))
    bad = any(s.status == "stale" for s in sources) or (trading and feed.status == "down")
    return Health(
        status="degraded" if bad else "ok",
        now=now,
        config_version=st.loaded.version,
        trading_day=trading,
        tier=ingest.session_tier(now, trading, st.cfg),
        feed=feed,
        brokers=brokers,
        sources=sources,
    )


@router.get("/data/coverage", response_model=Coverage)
async def coverage(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> Coverage:
    global _coverage_cache
    if _coverage_cache and time.monotonic() - _coverage_cache[0] < _COVERAGE_TTL_S:
        return _coverage_cache[1]
    result = Coverage(computed_at=st.clock.now(), **await ingest.coverage(session))
    _coverage_cache = (time.monotonic(), result)
    return result
