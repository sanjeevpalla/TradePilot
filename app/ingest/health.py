"""Source health (HLD §5.1.4): N consecutive failures mark a source stale and raise an alert.

State is kept in memory and mirrored to Redis ``health:{source}`` for the API and dashboard.
A stale source is sent to Telegram by the delivery worker's alert check (on a transition).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from redis.asyncio import Redis

log = logging.getLogger(__name__)


@dataclass
class SourceState:
    status: str = "unknown"  # ok / failing / stale
    failures: int = 0
    last_ok: datetime | None = None
    last_error: str | None = None


class HealthTracker:
    def __init__(self, redis: Redis | None, stale_after: int):
        self._redis = redis
        self._stale_after = stale_after
        self.states: dict[str, SourceState] = {}

    def _state(self, source: str) -> SourceState:
        return self.states.setdefault(source, SourceState())

    async def ok(self, source: str, now: datetime, fetched: int, new: int) -> None:
        s = self._state(source)
        if s.status == "stale":
            log.warning("source recovered", extra={"source": source})
        s.status, s.failures, s.last_ok, s.last_error = "ok", 0, now, None
        await self._mirror(source, s, {"last_fetched": fetched, "last_new": new})

    async def fail(self, source: str, now: datetime, error: str) -> None:
        s = self._state(source)
        s.failures += 1
        s.last_error = error
        if s.failures >= self._stale_after and s.status != "stale":
            s.status = "stale"
            log.error(
                "source stale",
                extra={
                    "source": source,
                    "failures": s.failures,
                    "error": error,
                    "alert": True,
                    "notify": False,
                },  # fmt: skip
            )
        elif s.status != "stale":
            s.status = "failing"
            log.warning(
                "source poll failed", extra={"source": source, "failures": s.failures, "error": error}
            )
        await self._mirror(source, s, {"last_failure": now.isoformat()})

    async def _mirror(self, source: str, s: SourceState, extra: dict) -> None:
        if self._redis is None:
            return
        mapping = {
            "status": s.status,
            "failures": s.failures,
            "last_ok": s.last_ok.isoformat() if s.last_ok else "",
            "last_error": s.last_error or "",
            **{k: str(v) for k, v in extra.items()},
        }
        try:
            await self._redis.hset(f"health:{source}", mapping=mapping)
        except Exception:  # health mirroring must never stop a collector
            log.warning("health mirror to redis failed", extra={"source": source}, exc_info=True)
