"""Strategy pipeline loop inside the pipeline-worker (HLD §6.2, §7.2).

Two triggers, in session on trading days only:
- ``candle_close``: a 5-minute candle closed (``candle.closed``): the whole universe is scored.
- ``new_cluster``: the Researcher assessed a stock cluster (``clusters.assessed``): only its tickers, at once,
  so news does not wait up to 5 minutes for the next candle.

Runs never overlap: a Redis lock guards them (one live run at a time, also across workers), and triggers
arriving during a run are merged into the next one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as _time
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import AppConfig
from app.core.streams import stream_tail
from app.ingest.calendar import TradingCalendar
from app.learning.challenger import effective
from app.metrics.service import pause_reason
from app.strategy.guard import system_pause
from app.strategy.pipeline import run_pipeline

log = logging.getLogger("app.strategy")

HEARTBEAT_KEY = "worker:strategy"
LOCK_KEY = "lock:pipeline"
LOCK_TTL_S = 240


def in_session(cfg: AppConfig, calendar: TradingCalendar, clock: Clock) -> bool:
    local = clock.now().astimezone(ZoneInfo(cfg.timezone))
    return (
        calendar.is_trading_day(local.date())
        and cfg.session.market_open <= local.time() <= cfg.session.market_close
    )


async def run_strategy(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    calendar: TradingCalendar,
    clock: Clock,
    redis: Redis,
    stop: asyncio.Event,
    poll_s: float = 5.0,
) -> None:
    ids = {s: await stream_tail(redis, s) for s in ("candle.closed", "clusters.assessed")}
    full = False
    scope: set[str] = set()
    log.info("strategy pipeline started")
    while not stop.is_set():
        with contextlib.suppress(Exception):
            await redis.set(HEARTBEAT_KEY, str(int(_time.time())))
        try:
            res = await redis.xread(ids, block=int(poll_s * 1000), count=500)
        except Exception:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_s)
            continue
        for stream, entries in res or []:
            ids[stream] = entries[-1][0]
            for _, f in entries:
                if stream == "candle.closed" and f.get("interval") == "5m":
                    full = True
                elif stream == "clusters.assessed" and f.get("scope") == "stock":
                    scope.update(s for s in (f.get("symbols") or "").split(",") if s)
        if not (full or scope) or not in_session(cfg, calendar, clock):
            full, scope = False, set()
            continue
        if not await redis.set(LOCK_KEY, "1", nx=True, ex=LOCK_TTL_S):
            continue  # another run holds the lock: keep the triggers for the next pass
        trigger, run_scope = ("candle_close", None) if full else ("new_cluster", set(scope))
        full, scope = False, set()
        try:
            async with sessions() as s:
                paused = await pause_reason(s)
                eff = await effective(s, cfg, config_version)  # the approved champion, from the next run on
                guard = (await system_pause(s, redis, eff.cfg, calendar, clock.now())).reason
            run = await run_pipeline(sessions, eff.cfg, eff.version, calendar, clock.now(), trigger,
                                     scope=run_scope, redis=redis, paused=paused, guard=guard)  # fmt: skip
            info = {"run_id": run.id, "trigger": trigger, "candidates": run.candidates, "cards": run.cards}
            if guard:
                info["guard"] = guard
            log.info("pipeline run", extra=info | {"ms": run.duration_ms})
        except Exception:
            log.exception("pipeline run failed", extra={"alert": True, "notify": False})  # pipeline:failing
        finally:
            with contextlib.suppress(Exception):
                await redis.delete(LOCK_KEY)
