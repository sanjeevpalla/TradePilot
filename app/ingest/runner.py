"""Per-source polling loops (HLD §5.1.4): tiered intervals, backoff, cool-off, health."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Protocol

from app.core.clock import IST, Clock, polling_tier
from app.core.config import AppConfig, SourceConfig
from app.ingest.calendar import TradingCalendar
from app.ingest.health import HealthTracker
from app.ingest.http_policy import BudgetExceeded, FetchError, RateLimited, backoff_delay
from app.ingest.types import RawItem

log = logging.getLogger(__name__)


class Collector(Protocol):
    name: str
    cfg: SourceConfig

    async def poll(self, now: datetime) -> list[RawItem]: ...


class Store(Protocol):
    async def save(self, items: list[RawItem]) -> list[int]: ...


def _until_next_ist_midnight(now: datetime) -> float:
    local = now.astimezone(IST)
    nxt = (local + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return (nxt - local).total_seconds()


class SourceLoop:
    def __init__(
        self,
        collector: Collector,
        store: Store,
        health: HealthTracker,
        calendar: TradingCalendar,
        app_cfg: AppConfig,
        clock: Clock,
        stop: asyncio.Event,
    ):
        self.c = collector
        self.store = store
        self.health = health
        self.calendar = calendar
        self.app_cfg = app_cfg
        self.clock = clock
        self.stop = stop
        self.failures = 0

    def interval(self, now: datetime) -> float:
        tier = polling_tier(now, self.calendar.is_trading_now(now), self.app_cfg.polling_tiers.session_window)
        return float(self.c.cfg.interval_for(tier))

    async def step(self) -> float:
        """Run one poll; return the delay before the next one."""
        now = self.clock.now()
        resume_at = getattr(self.c, "resume_at", lambda _n: None)(now)
        if resume_at is not None:
            return (resume_at - now).total_seconds()

        interval = self.interval(now)
        http = self.app_cfg.http
        try:
            items = await self.c.poll(now)
            new_ids = await self.store.save(items)
        except BudgetExceeded as e:
            await self.health.fail(self.c.name, now, str(e))
            log.error("daily request budget used up", extra={"source": self.c.name, "alert": True})
            return _until_next_ist_midnight(now)
        except RateLimited as e:
            self.failures += 1
            await self.health.fail(self.c.name, now, str(e))
            return max(
                interval,
                e.retry_after_s or 0.0,
                backoff_delay(self.failures, http.backoff_base_s, http.backoff_max_s),
            )
        except FetchError as e:
            self.failures += 1
            await self.health.fail(self.c.name, now, str(e))
            return max(interval, backoff_delay(self.failures, http.backoff_base_s, http.backoff_max_s))
        except Exception as e:  # a bug in one collector must not stop the others
            self.failures += 1
            log.exception("collector error", extra={"source": self.c.name})
            await self.health.fail(self.c.name, now, f"{type(e).__name__}: {e}")
            return max(interval, backoff_delay(self.failures, http.backoff_base_s, http.backoff_max_s))

        self.failures = 0
        await self.health.ok(self.c.name, now, fetched=len(items), new=len(new_ids))
        if new_ids:
            log.info("recorded", extra={"source": self.c.name, "new": len(new_ids), "fetched": len(items)})
        return interval

    async def run(self) -> None:
        while not self.stop.is_set():
            delay = await self.step()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), timeout=max(1.0, delay))
