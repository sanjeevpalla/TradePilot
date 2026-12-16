"""The API's watchdog (HLD §11): alerts that the delivery worker cannot send itself.

The delivery worker sends every other system alert, so its own death would go unnoticed: the API checks
its heartbeat once a minute and sends to Telegram directly. The API also has the backup volume, so it
reports a failed or stale database backup. Each problem is sent when it starts and when it ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as _time

from redis.asyncio import Redis

from app.core.clock import Clock
from app.core.config import AppConfig, Settings
from app.delivery import alerts
from app.delivery.deliver import Notifier
from app.delivery.telegram import Telegram
from app.delivery.worker import HEARTBEAT_KEY
from app.ingest import service as ingest

log = logging.getLogger(__name__)

BAD_KEY = "tg:bad:api"
EVERY_S = 60


async def check_once(
    redis: Redis, cfg: AppConfig, settings: Settings, clock: Clock, notifier: Notifier
) -> None:
    now = clock.now()
    beat_age: float | None = None
    with contextlib.suppress(Exception):
        beat = await redis.get(HEARTBEAT_KEY)
        if beat:
            beat_age = _time.time() - int(beat)
    bad = alerts.delivery_problems(beat_age, cfg.guard.delivery_stale_s)
    bad |= alerts.backup_problems(ingest.backup_status(settings, now))
    for msg in await alerts.transitions(redis, bad, BAD_KEY):
        await notifier.once(f"api_alert:{abs(hash(msg)) % 10**8}:{now:%Y%m%d%H%M}", msg)


async def run_watchdog(
    redis: Redis, cfg: AppConfig, settings: Settings, clock: Clock, start_delay_s: float | None = None
) -> None:
    """Runs until cancelled. The first check waits for the worker to start after a stack restart."""
    tg = Telegram(settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id)
    notifier = Notifier(tg, redis, cfg.delivery.telegram)
    try:
        await asyncio.sleep(cfg.guard.delivery_stale_s if start_delay_s is None else start_delay_s)
        while True:
            try:
                await check_once(redis, cfg, settings, clock, notifier)
            except Exception:
                log.exception("watchdog check failed")
            await asyncio.sleep(EVERY_S)
    finally:
        await tg.aclose()
