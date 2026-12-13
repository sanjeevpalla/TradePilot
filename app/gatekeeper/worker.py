"""Gatekeeper loop inside the pipeline-worker (HLD §4).

The queue is news_item rows with processed_at NULL, so nothing is lost when Redis or the worker was down:
the ``news.raw`` stream only wakes the loop early. If the nlp-service is down the batch waits; after
``EMBED_WAIT_S`` it is processed without the semantic step (exact and near-duplicate still run) and an alert
is logged, so news keeps flowing at the cost of possible duplicate clusters.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from redis.asyncio import Redis

from app.gatekeeper.engine import Gatekeeper
from app.nlp.client import EmbedderUnavailable

log = logging.getLogger("app.gatekeeper")

EMBED_WAIT_S = 120
STATS_EVERY_S = 300
HEARTBEAT_KEY = "worker:gatekeeper"


async def run_gatekeeper(gk: Gatekeeper, redis: Redis, batch_size: int, poll_s: float, stop: asyncio.Event):
    await gk.warm()
    log.info("gatekeeper started", extra={"near_dup_window": len(gk.near)})
    embed_down_since: float | None = None
    last_stats = time.monotonic()
    last_id = "$"
    while not stop.is_set():
        n = 0
        try:
            degraded = embed_down_since is not None and time.monotonic() - embed_down_since > EMBED_WAIT_S
            n = await gk.run_batch(allow_without_embeddings=degraded)
            if embed_down_since is not None and not degraded:
                log.info("nlp-service back; semantic dedup on")
                embed_down_since = None
        except EmbedderUnavailable as e:
            if embed_down_since is None:
                embed_down_since = time.monotonic()
                log.error("nlp-service unavailable: news waits, then semantic dedup is skipped",
                          extra={"error": str(e), "alert": True})  # fmt: skip
        except Exception:
            log.exception("gatekeeper batch failed", extra={"alert": True})
        with contextlib.suppress(Exception):
            await redis.set(HEARTBEAT_KEY, str(int(time.time())))
        if time.monotonic() - last_stats > STATS_EVERY_S and gk.stats:
            log.info("gatekeeper stats", extra={"counts": dict(gk.stats)})
            gk.stats.clear()
            last_stats = time.monotonic()
        if n >= batch_size:
            continue  # backlog: keep going
        try:  # wake on news.raw, or after poll_s
            res = await redis.xread({"news.raw": last_id}, block=int(poll_s * 1000), count=100)
            if res:
                last_id = res[-1][1][-1][0]
        except Exception:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_s)
