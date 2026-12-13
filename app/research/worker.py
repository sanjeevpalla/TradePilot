"""Researcher loop inside the pipeline-worker (HLD §4). The queue is event_cluster.research_pending, so
nothing is lost when Redis or the worker was down; ``clusters.updated`` only wakes the loop early."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from redis.asyncio import Redis

from app.nlp.client import EmbedderUnavailable
from app.research.engine import Researcher
from app.research.service import HEARTBEAT_KEY

log = logging.getLogger("app.research")

STATS_EVERY_S = 300


async def run_researcher(
    rs: Researcher, redis: Redis, llm_mode: Callable[[], str], poll_s: float, stop: asyncio.Event
):
    """``llm_mode`` is read every loop: the LLM turns itself off when its key is rejected."""
    log.info("researcher started", extra={"llm_mode": llm_mode()})
    last_stats = time.monotonic()
    last_cal = -1e9
    last_id = "$"
    down_since: float | None = None
    while not stop.is_set():
        n = 0
        if time.monotonic() - last_cal > rs.calibration_refresh_s:
            try:
                await rs.refresh_calibration()
            except Exception:
                log.warning("calibration reload failed; keeping the previous table", exc_info=True)
            last_cal = time.monotonic()
        try:
            n = await rs.run_batch()
            if down_since is not None:
                log.info("FinBERT back; assessments resume")
                down_since = None
        except EmbedderUnavailable as e:
            if down_since is None:
                down_since = time.monotonic()
                msg = "FinBERT unavailable and no LLM: clusters wait"
                log.error(msg, extra={"error": str(e), "alert": True})
        except Exception:
            log.exception("researcher batch failed", extra={"alert": True})
        with contextlib.suppress(Exception):
            await redis.set(HEARTBEAT_KEY, str(int(time.time())))
            await redis.hset("researcher:llm", mapping={"mode": llm_mode()})
        if time.monotonic() - last_stats > STATS_EVERY_S and rs.stats:
            log.info("researcher stats", extra={"counts": dict(rs.stats)})
            rs.stats.clear()
            last_stats = time.monotonic()
        if n > 0:
            continue
        try:
            res = await redis.xread({"clusters.updated": last_id}, block=int(poll_s * 1000), count=100)
            if res:
                last_id = res[-1][1][-1][0]
        except Exception:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_s)
