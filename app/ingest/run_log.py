"""Heartbeat of the ingestor process into ``ingest_run`` (HLD §11): makes downtime visible.

The data recovery itself does not depend on this log: every source works out its own gap from the
data it has stored (last filing, last sitemap item, last snapshot, missing daily candles), so a
network outage while the process runs is recovered the same way as a power cut.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.db.repos import ops

log = logging.getLogger(__name__)

BEAT_S = 30


async def heartbeat(sessions: async_sessionmaker[AsyncSession], clock: Clock, stop: asyncio.Event) -> None:
    async with sessions.begin() as s:
        last = await ops.current_run(s)
        run_id = await ops.start_run(s, clock.now())
    if last is not None:
        gap = (clock.now() - last.last_seen_at).total_seconds()
        if gap > 120:
            log.warning(
                "ingestor was down; sources are catching up",
                extra={
                    "down_from": last.last_seen_at.isoformat(),
                    "down_s": round(gap),
                    "clean_stop": last.stopped_cleanly,
                },
            )
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=BEAT_S)
        try:
            async with sessions.begin() as s:
                await ops.beat(s, run_id, clock.now(), clean=stop.is_set())
        except Exception:  # the database may be briefly away; the next beat retries
            log.warning("heartbeat failed", exc_info=True)
