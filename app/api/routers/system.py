from __future__ import annotations

import time
from dataclasses import asdict

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import (
    BackupStatus,
    BrokerSessionStatus,
    Coverage,
    Datasets,
    DatasetTable,
    DeliveryStatus,
    Downtime,
    FeedStatus,
    GatekeeperStatus,
    GlobalAnalystStatus,
    Health,
    ResearcherStatus,
    SourceHealth,
    StrategyStatus,
)
from app.core.clock import IST
from app.delivery import service as delivery
from app.gatekeeper import service as gatekeeper
from app.ingest import service as ingest
from app.intel import service as intel
from app.research import service as research
from app.strategy import service as strategy

router = APIRouter(tags=["system"], dependencies=[Depends(require_user)])

_COVERAGE_TTL_S = 600  # counting candles is a full scan; cache it
_coverage_cache: tuple[float, Coverage] | None = None
_datasets_cache: tuple[float, Datasets] | None = None


@router.get("/health", response_model=Health)
async def health(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> Health:
    now = st.clock.now()
    trading = st.calendar.is_trading_now(now)
    ist = now.astimezone(IST)
    hours = st.calendar.market_hours(ist.date(), st.cfg.session.market_open, st.cfg.session.market_close)
    market_open = hours is not None and hours[0] <= ist.time() < hours[1]
    stats = {r[0]: r for r in await ingest.recording_stats(session, now)}
    sources = []
    for h in await ingest.source_health(st.redis, st.cfg, st.settings):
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
            **asdict(await ingest.broker_status(session, b, now, st.cfg)),
            configured=ingest.broker_configured(st.settings, b),
        )
        for b in ("kite", "fyers")
    ]
    feed = FeedStatus(**await ingest.feed_status(st.redis))
    backup = BackupStatus(**ingest.backup_status(st.settings, now))
    gk = GatekeeperStatus(**await gatekeeper.status(session, st.redis, now))
    rs = ResearcherStatus(**await research.status(session, st.redis, now))
    ga = GlobalAnalystStatus(**await intel.status(session, st.redis, st.cfg, st.calendar, now))
    sg = StrategyStatus(**await strategy.status(session, st.redis, st.cfg, now))
    dl = DeliveryStatus(**await delivery.status(session, st.redis, st.cfg, st.settings, now))
    bad = (
        any(s.status == "stale" for s in sources)
        or (market_open and feed.status == "down")  # after the close the last status is stale, not a fault
        or backup.status in ("stale", "failed")
        or any(b.rejected_at is not None for b in brokers)
        or gk.status == "down"
        or rs.status == "down"
        or ga.status == "down"
        or sg.status == "down"
        or dl.status == "down"
    )
    return Health(
        status="degraded" if bad else "ok",
        now=now,
        config_version=st.loaded.version,
        trading_day=trading,
        market_open=market_open,
        tier=ingest.session_tier(now, trading, st.cfg),
        feed=feed,
        brokers=brokers,
        sources=sources,
        backup=backup,
        gatekeeper=gk,
        researcher=rs,
        global_analyst=ga,
        strategy=sg,
        delivery=dl,
    )


@router.get("/data/coverage", response_model=Coverage)
async def coverage(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> Coverage:
    global _coverage_cache
    if _coverage_cache and time.monotonic() - _coverage_cache[0] < _COVERAGE_TTL_S:
        return _coverage_cache[1]
    result = Coverage(computed_at=st.clock.now(), **await ingest.coverage(session))
    _coverage_cache = (time.monotonic(), result)
    return result


@router.get("/data/datasets", response_model=Datasets)
async def datasets(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> Datasets:
    global _datasets_cache
    if _datasets_cache and time.monotonic() - _datasets_cache[0] < 60:
        return _datasets_cache[1]
    tables = [DatasetTable(**t) for t in await ingest.dataset_tables(session)]
    result = Datasets(computed_at=st.clock.now(), tables=tables)
    _datasets_cache = (time.monotonic(), result)
    return result


@router.get("/data/downtime", response_model=Downtime)
async def downtime(session: AsyncSession = Depends(db)) -> Downtime:
    return Downtime(**await ingest.downtime(session))
