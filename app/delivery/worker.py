"""Delivery loop inside the pipeline-worker (HLD §5.6, §7.3).

- New cards (``cards.new`` from the pipeline, and any card not sent yet): the LLM "Why", Telegram, dashboard.
- Each closed 1-minute candle (``candle.closed``), and at least once a minute: the lifecycle of open cards.
- After the forced exit: the theoretical outcome of every candidate that was not issued (once a day).
- Every ``journal_sync_s`` in session: the day's Kite fills (read-only), matched to cards.
- At 09:05: the pre-market watchlist (top stocks by |S|), stored and sent once.
- Once a minute: system alerts on a transition (HLD §11), the 08:30 Kite reminder, excluded gaps, and the
  No-Trade Day note.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import time as _time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import AppConfig, Settings
from app.core.ntp import clock_offset
from app.core.streams import stream_tail
from app.db.repos import health as health_repo
from app.db.repos import intel as intel_repo
from app.db.repos import settings as settings_repo
from app.db.repos import strategy as strategy_repo
from app.delivery import alerts
from app.delivery.deliver import Notifier, announce_changes, deliver_new_cards, publish
from app.delivery.journal import sync_journal
from app.delivery.tracker import FINAL
from app.delivery.tracking import price_candidates, track_cards
from app.delivery.watchlist import build_watchlist
from app.ingest import service as ingest
from app.ingest.calendar import TradingCalendar
from app.ingest.kite import KiteError, KiteRest
from app.ingest.sessions import SessionStore, TokenCipher
from app.llm.client import LlmClient
from app.metrics.exporter import CLOCK_KEY
from app.metrics.service import evaluate_kill_switch
from app.strategy.guard import GuardState, system_pause

log = logging.getLogger("app.delivery")

HEARTBEAT_KEY = "worker:delivery"
WORKER_KEYS = ("gatekeeper", "researcher", "global_analyst", "strategy")
WORKER_STALE_S = 180
TRACK_EVERY_S = 60
ALERT_EVERY_S = 60


class _Timer:
    def __init__(self, every_s: float):
        self.every, self.last = every_s, 0.0

    def due(self) -> bool:
        now = _time.monotonic()
        if now - self.last >= self.every:
            self.last = now
            return True
        return False


async def _workers(redis: Redis, now: datetime) -> dict[str, str]:
    out = {}
    for name in WORKER_KEYS:
        with contextlib.suppress(Exception):
            beat = await redis.get(f"worker:{name}")
            if beat:
                out[name] = "down" if now.timestamp() - int(beat) > WORKER_STALE_S else "ok"
    return out


class ClockCheck:
    """SNTP offset, refreshed every ``guard.ntp_every_min`` (the last good value is kept between checks)."""

    def __init__(self) -> None:
        self.at = -1e9
        self.offset: float | None = None

    async def offset_now(self, cfg: AppConfig, redis: Redis | None = None) -> float | None:
        if _time.monotonic() - self.at >= cfg.guard.ntp_every_min * 60:
            self.at = _time.monotonic()
            try:
                self.offset = await clock_offset(cfg.guard.ntp_server)
            except Exception as e:  # no network: the feed and source alerts cover that
                log.warning("clock check failed", extra={"error": f"{type(e).__name__}: {e}"[:200]})
                self.offset = None
            if redis is not None:
                with contextlib.suppress(Exception):
                    if self.offset is None:
                        await redis.delete(CLOCK_KEY)
                    else:
                        await redis.hset(
                            CLOCK_KEY, mapping={"offset": f"{self.offset:.4f}", "at": str(int(_time.time()))}
                        )
        return self.offset


async def check_alerts(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, settings: Settings, calendar: TradingCalendar,
    notifier: Notifier, redis: Redis, now: datetime, clock: ClockCheck | None = None,
) -> None:  # fmt: skip
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    day = local.date()
    trading = calendar.is_trading_day(day)
    g = cfg.guard
    kite_ok, bias, guard, failed, excluded = True, None, GuardState(False), 0, {}
    inferred: dict[str, tuple[int, int]] = {}
    inferred_base: dict[str, tuple[int, int]] = {}
    llm = db_error = None
    try:
        async with sessions() as s:
            kite_ok = (await ingest.broker_status(s, "kite", now)).valid
            if trading:
                bias = await intel_repo.bias_as_of(s, day, now)
                guard = await system_pause(s, redis, cfg, calendar, now)
                runs = await strategy_repo.recent_runs(s, max(g.pipeline_fail_alert, 1))
                for r in runs:
                    if r.status != "failed" or r.trading_day != day:
                        break
                    failed += 1
                excluded = await strategy_repo.excluded_today(s, day)
            midnight = datetime.combine(day, datetime.min.time(), tz)
            inferred = await health_repo.inferred_by_source(s, midnight)
            base_from = midnight - timedelta(days=g.inferred_ts_base_days)
            inferred_base = await health_repo.inferred_by_source(s, base_from, midnight)
            llm = await health_repo.llm_rates(s, now, g.llm_window, g.llm_baseline_days)
    except Exception as e:
        db_error = type(e).__name__
        log.warning("alert check: database unreachable", extra={"error": str(e)[:200]})
    bad = alerts.problems(
        sources=await ingest.source_health(redis, cfg, settings),
        feed=await ingest.feed_status(redis),
        kite_logged_in=kite_ok,
        workers=await _workers(redis, now),
        local=local,
        trading_day=trading,
        market_open=cfg.session.market_open,
        market_close=cfg.session.market_close,
        kite_check_at=cfg.delivery.kite_login_check_at,
    )
    bad |= alerts.health_problems(
        g, guard=guard.reasons, in_session=guard.in_session, failed_runs=failed,
        clock_offset=await clock.offset_now(cfg, redis) if clock is not None else None,
        inferred=inferred, inferred_base=inferred_base, llm=llm, db_error=db_error,
    )  # fmt: skip
    bad |= alerts.special_session_problems(calendar.upcoming_specials(day, cfg.calendar.special_warn_days))
    bad |= alerts.event_calendar_problems(cfg.vetoes.event_windows, now, cfg.vetoes.event_warn_days)
    for msg in await alerts.transitions(redis, bad):
        await notifier.once(f"alert:{abs(hash(msg)) % 10**8}:{local:%Y%m%d%H%M}", msg)
    if (
        trading
        and not kite_ok
        and db_error is None
        and g.kite_reminder_at <= local.time() < cfg.session.market_close
    ):
        await notifier.once(f"kite_reminder:{day}", alerts.kite_reminder_text(g.dashboard_url), 86_400)
    for sym, reason in excluded.items():
        await notifier.once(f"gap:{day}:{sym}", alerts.gap_text(sym, reason), 86_400)
    risk_off = bias is not None and bias.label == "risk_off"
    if trading and risk_off and local.time() >= cfg.delivery.no_trade_day_at:
        text = alerts.no_trade_day_text(bias.risk_off_reasons if bias else None)
        await notifier.once(f"no_trade:{local.date()}", text, 86_400)


async def paper_auto_take(sessions: async_sessionmaker[AsyncSession], cfg: AppConfig) -> bool:
    """The Settings page's value when the trader set one, else the file's; read on every tick."""
    async with sessions() as s:
        stored = await settings_repo.current(s)
    return bool(stored.get("delivery.paper_auto_take", cfg.delivery.paper_auto_take))


async def kill_switch(sessions, cfg: AppConfig, notifier: Notifier, redis: Redis, now: datetime) -> None:
    async with sessions.begin() as s:
        reason = await evaluate_kill_switch(s, cfg, now)
    if reason:
        text = f"⏸ <b>Cards paused</b> (kill switch): {html.escape(reason)}. Review, then resume on Metrics."
        await notifier.once(f"pause:{now:%Y%m%d%H%M}", text, 86_400)
        await publish(redis, type="paused", reason=reason)


async def _kite_rows(
    cfg: AppConfig, settings: Settings, store: SessionStore, now: datetime
) -> list[dict] | None:
    sess = await store.load("kite", now)
    if sess is None or not settings.kite_api_key:
        return None
    kite = KiteRest(cfg.kite, settings.kite_api_key, sess.access_token)
    try:
        return await kite.trades()
    finally:
        await kite.aclose()


async def run_delivery(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    settings: Settings,
    llm: LlmClient | None,
    notifier: Notifier,
    calendar: TradingCalendar,
    clock: Clock,
    redis: Redis,
    stop: asyncio.Event,
    poll_s: float = 5.0,
) -> None:
    tz = ZoneInfo(cfg.timezone)
    ids = {s: await stream_tail(redis, s) for s in ("candle.closed", "cards.new")}
    track_t, alert_t = _Timer(TRACK_EVERY_S), _Timer(ALERT_EVERY_S)
    clock_check = ClockCheck()
    journal_t = _Timer(cfg.delivery.journal_sync_s)
    store = SessionStore(sessions, TokenCipher(settings.token_key.get_secret_value())) \
        if settings.token_key.get_secret_value() else None  # fmt: skip
    priced_day = watch_day = None
    log.info("delivery started", extra={"telegram": notifier.enabled})
    while not stop.is_set():
        with contextlib.suppress(Exception):
            await redis.set(HEARTBEAT_KEY, str(int(_time.time())))
        minute = False
        try:
            res = await redis.xread(ids, block=int(poll_s * 1000), count=1000)
            for stream, entries in res or []:
                ids[stream] = entries[-1][0]
                if stream == "candle.closed" and any(f.get("interval") == "1m" for _, f in entries):
                    minute = True
        except Exception:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_s)
        now = clock.now()
        local = now.astimezone(tz)
        day = local.date()
        trading = calendar.is_trading_day(day)
        try:
            if trading:
                if watch_day != day and await build_watchlist(sessions, cfg, calendar, notifier, now):
                    watch_day = day
                await deliver_new_cards(sessions, cfg, llm, notifier, redis, day, now)
                if minute or track_t.due():
                    changes = await track_cards(
                        sessions, cfg, day, now, auto_take=await paper_auto_take(sessions, cfg)
                    )
                    await announce_changes(sessions, changes, notifier, redis)
                    if any(c.status in FINAL for c in changes):
                        await kill_switch(sessions, cfg, notifier, redis, now)
                close = datetime.combine(day, cfg.strategy.plan.force_exit, tz) + timedelta(minutes=5)
                if priced_day != day and now >= close:
                    n = await price_candidates(sessions, cfg, day, now)
                    priced_day = day
                    log.info("counterfactuals priced", extra={"candidates": n})
                in_hours = cfg.session.market_open <= local.time() <= (close + timedelta(minutes=30)).time()
                if store is not None and in_hours and journal_t.due():
                    try:
                        rows = await _kite_rows(cfg, settings, store, now)
                        if rows is not None:
                            out = await sync_journal(sessions, rows, day, now, cfg.delivery.match_window_min)
                            if out["new"] or out["matched"]:
                                log.info("journal sync", extra=out)
                    except KiteError as e:
                        log.warning("journal sync failed", extra={"error": str(e)[:200]})
            if alert_t.due():
                await check_alerts(sessions, cfg, settings, calendar, notifier, redis, now, clock_check)
        except Exception:
            log.exception("delivery pass failed")
