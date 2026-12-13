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
from app.learning.overrides import apply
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


async def claim(sessions: async_sessionmaker[AsyncSession], clock: Clock) -> tuple[int, dict, str] | None:
    """(replay id, learned overrides it runs with, its config version), or None when the queue is empty."""
    async with sessions.begin() as s:
        rp = await repo.next_queued(s)
        if rp is None:
            return None
        rp.status, rp.started_at = "running", clock.now()
        return rp.id, dict(rp.overrides or {}), rp.config_version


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
            claimed = await claim(sessions, clock)
            if claimed is None:
                continue
            rid, overrides, version = claimed
            log.info("replay started", extra={"replay_id": rid, "overrides": overrides})
            try:
                run_cfg = apply(cfg, overrides)
            except ValueError as e:
                async with sessions.begin() as s:
                    await repo.update_replay(s, rid, status="failed", finished_at=clock.now(),
                                             error=f"overrides do not apply: {e}"[:2000])  # fmt: skip
                continue
            run_version = version if overrides else config_version
            status = await run_replay(sessions, run_cfg, run_version, calendar, rid, clock.now)
            log.info("replay finished", extra={"replay_id": rid, "status": status})
        except Exception:
            log.exception("replay loop failed")
