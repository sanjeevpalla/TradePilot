"""Scheduler for non-news datasets (HLD §5.1: exchange data, derivatives, macro).

A dataset runs either every ``interval_s`` (per polling tier) or once a day after each ``daily_at`` time
(IST). A daily run that fails, or finds the day's file not yet published, is retried every ``retry_s``.
Done markers live in Redis (``dataset:{name}:{date}:{HHMM}``), so a restart does not repeat a run.
Health is reported like the news sources (``health:{name}``), so the dashboard shows both.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST, Clock, polling_tier
from app.core.config import AppConfig, DatasetConfig, Settings
from app.db.repos import datasets as repo
from app.ingest.calendar import TradingCalendar
from app.ingest.health import HealthTracker
from app.ingest.http_policy import BudgetExceeded, FetchError, PoliteClient, RateLimited, nse_get

log = logging.getLogger(__name__)


class NotPublishedYet(Exception):
    """The day's file is not out yet; try again later (not a source failure)."""


@dataclass
class JobContext:
    name: str
    cfg: DatasetConfig
    app_cfg: AppConfig
    settings: Settings
    http: PoliteClient
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    calendar: TradingCalendar
    backfill: bool = False  # backfill command: refetch the whole catch-up window, skipping stored days

    def option(self, key: str, default: Any = None) -> Any:
        return self.cfg.options.get(key, default)

    def secret(self, field: str) -> str:
        value = getattr(self.settings, field, "")
        return value.get_secret_value() if hasattr(value, "get_secret_value") else str(value or "")

    async def get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        referer: str | None = None,
    ) -> bytes:
        """GET through the polite client, with the NSE session-cookie rule (``nse_get``)."""
        h = dict(headers or {})
        if referer or self.cfg.referer:
            h["Referer"] = referer or self.cfg.referer or ""
        res = await nse_get(self.http, self.name, url, budget=self.cfg.daily_budget, params=params, headers=h)
        return res.content

    async def get_json(self, url: str, **kw: Any) -> Any:
        body = await self.get(url, **kw)
        try:
            return json.loads(body)
        except ValueError as e:
            raise FetchError(f"invalid JSON ({len(body)} bytes) from {url.split('?')[0]}") from e

    async def get_dated(self, url_template: str, day: date) -> bytes | None:
        """A dated archive file; None when the server says it does not exist (404)."""
        url = url_template.format(ddmmyyyy=day.strftime("%d%m%Y"), yyyymmdd=day.strftime("%Y%m%d"))
        try:
            return await self.get(url)
        except FetchError as e:
            if e.status == 404:
                return None
            raise

    def missing_days(self, now: datetime, last: date | None) -> list[date]:
        """Trading days from the day after ``last`` up to today, at most ``catchup_days`` back."""
        today = now.astimezone(IST).date()
        earliest = today - timedelta(days=max(self.cfg.catchup_days, 0))
        start = max(earliest, last + timedelta(days=1)) if last else earliest
        days = []
        d = start
        while d <= today:
            if self.calendar.is_trading_day(d):
                days.append(d)
            d += timedelta(days=1)
        return days


class Dataset(Protocol):
    async def run(self, now: datetime) -> int: ...


def published_at(ctx: JobContext, day: date, now: datetime) -> datetime:
    """When a dated file became available (HLD §5.1.6): today's file counts from now (when it was
    fetched); an older day's file from its scheduled publication time (the first ``daily_at``)."""
    if day >= now.astimezone(IST).date() or not ctx.cfg.daily_at:
        return now
    return min(now, datetime.combine(day, ctx.cfg.daily_at[0], tzinfo=IST))


async def run_dated(
    ctx: JobContext,
    now: datetime,
    model: type,
    fetch_one: Callable[[date, datetime], Awaitable[int | None]],
) -> int:
    """Fetch each missing trading day of a dated archive. ``fetch_one(day, available_at)`` returns
    rows stored, or None when the file does not exist. Today's missing file means "not published
    yet"; an older one is skipped with a warning (e.g. a holiday missing from the calendar)."""
    async with ctx.sessions() as s:
        if ctx.backfill:
            have, last = set(await repo.distinct_dates(s, model)), None
        else:
            have, last = set(), await repo.last_date(s, model)
    today = now.astimezone(IST).date()
    total = 0
    pending_today = False
    for day in ctx.missing_days(now, last):
        if day in have:
            continue
        try:
            n = await fetch_one(day, published_at(ctx, day, now))
        except (
            zipfile.BadZipFile
        ) as e:  # a damaged file on NSE's side (combineoi of 2025-06-30): skip that day
            log.warning("archive file corrupt; skipped",
                        extra={"source": ctx.name, "day": day.isoformat(), "error": str(e)})  # fmt: skip
            continue
        finally:
            if ctx.backfill:
                await asyncio.sleep(float(ctx.option("backfill_gap_s", 1.0)))
        if n is None:
            if day == today:
                pending_today = True
            else:
                log.warning("archive file missing", extra={"source": ctx.name, "day": day.isoformat()})
            continue
        total += n
    if pending_today and total == 0:
        raise NotPublishedYet(f"{ctx.name}: file for {today} not published yet")
    return total


class DatasetLoop:
    def __init__(
        self,
        ds: Dataset,
        ctx: JobContext,
        health: HealthTracker,
        clock: Clock,
        stop: asyncio.Event,
    ):
        self.ds = ds
        self.ctx = ctx
        self.health = health
        self.clock = clock
        self.stop = stop
        self.failures = 0
        self._retry_at: datetime | None = None

    @property
    def name(self) -> str:
        return self.ctx.name

    def _in_session(self, now: datetime) -> bool:
        s = self.ctx.app_cfg.session
        local = now.astimezone(IST)
        return (
            self.ctx.calendar.is_trading_day(local.date()) and s.market_open <= local.time() < s.market_close
        )

    def _due_slot(self, now: datetime) -> str | None:
        """The latest daily_at slot that has passed today, as a marker suffix."""
        local = now.astimezone(IST)
        passed = [t for t in self.ctx.cfg.daily_at if t <= local.time()]
        if not passed:
            return None
        return f"{local.date().isoformat()}:{max(passed).strftime('%H%M')}"

    async def _run(self, now: datetime) -> bool:
        """One run with health and error handling. True when it completed."""
        try:
            n = await self.ds.run(now)
        except NotPublishedYet as e:
            log.info("not published yet; will retry", extra={"source": self.name, "detail": str(e)})
            return False
        except BudgetExceeded as e:
            await self.health.fail(self.name, now, str(e))
            log.error("daily request budget used up", extra={"source": self.name, "alert": True})
            return False
        except FetchError as e:
            self.failures += 1
            await self.health.fail(self.name, now, str(e))
            if isinstance(e, RateLimited) and e.retry_after_s:
                self._retry_at = now + timedelta(seconds=max(e.retry_after_s, self.ctx.cfg.retry_s))
            return False
        except Exception as e:  # one broken dataset must not stop the others
            self.failures += 1
            log.exception("dataset error", extra={"source": self.name})
            await self.health.fail(self.name, now, f"{type(e).__name__}: {e}")
            return False
        self.failures = 0
        await self.health.ok(self.name, now, fetched=n, new=n)
        if n:
            log.info("dataset stored", extra={"source": self.name, "rows": n})
        return True

    async def step(self) -> float:
        """Run if due; return the delay before the next check."""
        now = self.clock.now()
        cfg = self.ctx.cfg
        local_day = now.astimezone(IST).date()
        if self._retry_at and now < self._retry_at:
            return min(60.0, (self._retry_at - now).total_seconds())
        self._retry_at = None
        if cfg.trading_days_only and not self.ctx.calendar.is_trading_day(local_day):
            return 600.0
        if cfg.in_session_only and not self._in_session(now):
            return 30.0

        if cfg.interval_s is not None:
            tier = polling_tier(
                now, self.ctx.calendar.is_trading_now(now), self.ctx.app_cfg.polling_tiers.session_window
            )
            interval = float(cfg.interval_for(tier))
            if not await self._run(now):
                return float(min(cfg.retry_s, max(interval, 60.0 * min(self.failures, 15))))
            return interval

        slot = self._due_slot(now)
        if slot is None:
            return 60.0
        key = f"dataset:{self.name}:{slot}"
        if await self.ctx.redis.exists(key):
            return 60.0
        if await self._run(now):
            await self.ctx.redis.set(key, "1", ex=3 * 86400)
            return 60.0
        self._retry_at = self._retry_at or now + timedelta(seconds=cfg.retry_s)
        return 60.0

    async def run(self) -> None:
        while not self.stop.is_set():
            delay = await self.step()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), timeout=max(1.0, delay))
