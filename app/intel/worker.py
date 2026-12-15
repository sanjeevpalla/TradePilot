"""Global Analyst loop inside the pipeline-worker (HLD §4, §5.3).

Runs the Daily Market Bias at each ``run_at`` slot (08:45, 11:00, 13:00 IST) on trading days. After an
outage only the latest missed slot of the day is run (an 08:45 bias computed at 10:30 would be a lie about
08:45, so the run carries its real time). A macro cluster assessed by the Researcher re-runs the bias, at
most once per ``macro_rerun_min_s``. The schedule state lives in ``market_bias`` itself, so a restart never
repeats or skips a slot.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as _time
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import AppConfig
from app.core.streams import stream_tail
from app.db.repos import intel as repo
from app.ingest.calendar import TradingCalendar
from app.intel.global_analyst import run_bias
from app.llm.client import LlmClient

log = logging.getLogger("app.intel")

HEARTBEAT_KEY = "worker:global_analyst"
STREAM = "clusters.assessed"


def slot_trigger(slot: time) -> str:
    return f"scheduled {slot.strftime('%H:%M')}"


def due_slot(now_local: datetime, run_at: list[time], done: set[str], trading_day: bool) -> time | None:
    """The latest slot of today that has passed and has not run, or None. Earlier missed slots are skipped:
    only the newest one is worth computing."""
    if not trading_day:
        return None
    passed = [s for s in sorted(run_at) if s <= now_local.time()]
    if not passed:
        return None
    latest = passed[-1]
    return None if slot_trigger(latest) in done else latest


async def done_triggers(session: AsyncSession, day: date) -> set[str]:
    return {r.trigger for r in await repo.bias_runs(session, day)}


async def run_global_analyst(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    llm: LlmClient | None,
    calendar: TradingCalendar,
    clock: Clock,
    redis: Redis,
    stop: asyncio.Event,
    poll_s: float = 30.0,
) -> None:
    ga = cfg.global_analyst
    tz = ZoneInfo(cfg.timezone)
    last_id = await stream_tail(redis, STREAM)
    last_macro_run = 0.0
    macro_waiting = False
    log.info("global analyst started", extra={"run_at": [s.strftime("%H:%M") for s in ga.run_at]})
    while not stop.is_set():
        now = clock.now()
        local = now.astimezone(tz)
        try:
            async with sessions() as s:
                done = await done_triggers(s, local.date())
            slot = due_slot(local, ga.run_at, done, calendar.is_trading_day(local.date()))
            if slot is not None:
                await run_bias(sessions, cfg, config_version, llm, now, slot_trigger(slot))
                last_macro_run = _time.monotonic()
                macro_waiting = False
            elif macro_waiting and _time.monotonic() - last_macro_run >= ga.macro_rerun_min_s:
                # a macro rerun only refreshes a day that already has its first scheduled bias
                if calendar.is_trading_day(local.date()) and any(t.startswith("scheduled") for t in done):
                    await run_bias(sessions, cfg, config_version, llm, now, "macro")
                    last_macro_run = _time.monotonic()
                macro_waiting = False
        except Exception:
            log.exception("global analyst run failed", extra={"alert": True})
        with contextlib.suppress(Exception):
            await redis.set(HEARTBEAT_KEY, str(int(_time.time())))
        try:
            res = await redis.xread({STREAM: last_id}, block=int(poll_s * 1000), count=200)
            if res:
                entries = res[-1][1]
                last_id = entries[-1][0]
                if any(fields.get("scope") == "macro" for _, fields in entries):
                    macro_waiting = True
        except Exception:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_s)
