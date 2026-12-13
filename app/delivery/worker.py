"""Delivery loop inside the pipeline-worker (HLD §5.6, §7.3).

- New cards (``cards.new`` from the pipeline, and any card not sent yet): the LLM "Why", Telegram, dashboard.
- Each closed 1-minute candle (``candle.closed``), and at least once a minute: the lifecycle of open cards.
- After the forced exit: the theoretical outcome of every candidate that was not issued (once a day).
- Every ``journal_sync_s`` in session: the day's Kite fills (read-only), matched to cards.
- Once a minute: system alerts on a transition, and the No-Trade Day note.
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
from app.db.repos import intel as intel_repo
from app.delivery import alerts
from app.delivery.deliver import Notifier, announce_changes, deliver_new_cards, publish
from app.delivery.journal import sync_journal
from app.delivery.tracker import FINAL
from app.delivery.tracking import price_candidates, track_cards
from app.ingest import service as ingest
from app.ingest.calendar import TradingCalendar
from app.ingest.kite import KiteError, KiteRest
from app.ingest.sessions import SessionStore, TokenCipher
from app.llm.client import LlmClient
from app.metrics.service import evaluate_kill_switch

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


async def check_alerts(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, settings: Settings, calendar: TradingCalendar,
    notifier: Notifier, redis: Redis, now: datetime,
) -> None:  # fmt: skip
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    trading = calendar.is_trading_day(local.date())
    async with sessions() as s:
        kite = await ingest.broker_status(s, "kite", now)
        bias = await intel_repo.bias_as_of(s, local.date(), now) if trading else None
    bad = alerts.problems(
        sources=await ingest.source_health(redis, cfg, settings),
        feed=await ingest.feed_status(redis),
        kite_logged_in=kite.valid,
        workers=await _workers(redis, now),
        local=local,
        trading_day=trading,
        market_open=cfg.session.market_open,
        market_close=cfg.session.market_close,
        kite_check_at=cfg.delivery.kite_login_check_at,
    )
    for msg in await alerts.transitions(redis, bad):
        await notifier.once(f"alert:{abs(hash(msg)) % 10**8}:{local:%Y%m%d%H%M}", msg)
    risk_off = bias is not None and bias.label == "risk_off"
    if trading and risk_off and local.time() >= cfg.delivery.no_trade_day_at:
        text = alerts.no_trade_day_text(bias.risk_off_reasons if bias else None)
        await notifier.once(f"no_trade:{local.date()}", text, 86_400)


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
    ids = {"candle.closed": "$", "cards.new": "$"}
    track_t, alert_t = _Timer(TRACK_EVERY_S), _Timer(ALERT_EVERY_S)
    journal_t = _Timer(cfg.delivery.journal_sync_s)
    store = SessionStore(sessions, TokenCipher(settings.token_key.get_secret_value())) \
        if settings.token_key.get_secret_value() else None  # fmt: skip
    priced_day = None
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
                await deliver_new_cards(sessions, cfg, llm, notifier, redis, day, now)
                if minute or track_t.due():
                    changes = await track_cards(sessions, cfg, day, now)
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
                await check_alerts(sessions, cfg, settings, calendar, notifier, redis, now)
        except Exception:
            log.exception("delivery pass failed")
