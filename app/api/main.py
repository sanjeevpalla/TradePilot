"""API process role: ``uvicorn app.api.main:app`` (HLD §3.3, §9.1).

Routers are thin and call module services only; the API never runs the pipeline in a request.
"""

from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST
from redis.asyncio import Redis

from app.api import errors
from app.api.auth import LoginThrottle
from app.api.deps import AppState
from app.api.routers import (
    auth,
    bias,
    broker,
    cards,
    entities,
    evaluation,
    events,
    journal,
    learning,
    market,
    metrics,
    news,
    sentiment,
    system,
    watchlist,
    ws,
)
from app.api.routers import settings as settings_router
from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import reference as ref_repo
from app.db.session import make_engine, make_sessionmaker
from app.delivery.watchdog import run_watchdog
from app.ingest.calendar import TradingCalendar
from app.metrics import exporter


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    setup_logging(settings.log_level, settings.redis_url)
    loaded = load_config(settings.config_path)
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    calendar = TradingCalendar()
    async with sessions() as s:
        await ref_repo.load_calendar(s, calendar, loaded.config.calendar.segment)
    app.state.tp = AppState(settings, loaded, sessions, redis, SystemClock(), calendar, LoginThrottle())
    dog = asyncio.create_task(run_watchdog(redis, loaded.config, settings, SystemClock()), name="watchdog")
    yield
    dog.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await dog
    await redis.aclose()
    await engine.dispose()


app = FastAPI(title="TradePilot API", version="0.1.0", lifespan=lifespan)
errors.install(app)

v1 = APIRouter(prefix="/api/v1")
routers = (
    auth,
    system,
    broker,
    news,
    events,
    sentiment,
    market,
    bias,
    cards,
    journal,
    metrics,
    learning,
    evaluation,
    settings_router,
    watchlist,
    entities,
)
for r in (m.router for m in routers):
    v1.include_router(r)
app.include_router(v1)
app.include_router(ws.router)  # /ws/cards, outside /api/v1 (nginx proxies /ws/)


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request) -> Response:
    """Prometheus scrape (HLD §10). Not under /api: nginx does not proxy it; internal network only."""
    st: AppState = request.app.state.tp
    async with st.sessions() as s:
        body = await exporter.render(s, st.redis, st.cfg, st.settings, st.calendar, st.clock.now())
    return Response(body, media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Container liveness only; the authenticated /api/v1/health has the details."""
    return {"status": "ok"}
