"""Replay queue inside the pipeline-worker: runs queued replays one at a time, after the close by default."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import AppConfig
from app.db.repos import metrics as repo
from app.ingest.calendar import TradingCalendar
from app.replay.engine import reset, run_replay
from app.strategy.worker import in_session

log = logging.getLogger("app.replay")


async def requeue_interrupted(sessions: async_sessionmaker[AsyncSession], clock: Clock) -> None:
    """A replay left "running" by a stopped worker starts again from scratch."""
    async with sessions() as s:
        stuck = await repo.stale_running(s, clock.now())
    for rp in stuck:
        await reset(sessions, rp.id)
        async with sessions.begin() as s:
            await repo.update_replay(s, rp.id, status="queued", days_done=0, runs=0, cards=0)
        log.info("replay requeued", extra={"replay_id": rp.id})


async def claim(sessions: async_sessionmaker[AsyncSession], clock: Clock) -> int | None:
    async with sessions.begin() as s:
        rp = await repo.next_queued(s)
        if rp is None:
            return None
        rp.status, rp.started_at = "running", clock.now()
        return rp.id


async def run_replays(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    calendar: TradingCalendar,
    clock: Clock,
    stop: asyncio.Event,
) -> None:
    with contextlib.suppress(Exception):
        await requeue_interrupted(sessions, clock)
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=cfg.replay.poll_s)
        if stop.is_set():
            break
        if not cfg.replay.run_in_session and in_session(cfg, calendar, clock):
            continue
        try:
            rid = await claim(sessions, clock)
            if rid is None:
                continue
            log.info("replay started", extra={"replay_id": rid})
            status = await run_replay(sessions, cfg, config_version, calendar, rid, clock.now)
            log.info("replay finished", extra={"replay_id": rid, "status": status})
        except Exception:
            log.exception("replay loop failed")
