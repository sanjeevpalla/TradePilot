"""Read side of delivery for the API (System page)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig, Settings
from app.db.repos import delivery as repo
from app.delivery.alerts import BAD_KEY
from app.delivery.worker import HEARTBEAT_KEY

HEARTBEAT_STALE_S = 60


async def status(
    session: AsyncSession, redis: Redis, cfg: AppConfig, settings: Settings, now: datetime
) -> dict[str, Any]:
    beat = await redis.get(HEARTBEAT_KEY)
    beat_at = datetime.fromtimestamp(int(beat), now.tzinfo) if beat else None
    running = beat_at is not None and (now - beat_at).total_seconds() < HEARTBEAT_STALE_S
    day = now.astimezone(ZoneInfo(cfg.timezone)).date()
    telegram = bool(settings.telegram_bot_token.get_secret_value() and settings.telegram_chat_id)
    return {
        "status": "ok" if running else ("down" if beat_at else "unknown"),
        "heartbeat_at": beat_at,
        "telegram": "on" if telegram and cfg.delivery.telegram else "off",
        "open_cards": len(await repo.open_cards(session, day)),
        "fills_today": len(await repo.trades(session, day)),
        "unmatched_fills": len(await repo.trades(session, day, unmatched=True)),
        "alerts_open": sorted((await redis.hgetall(BAD_KEY)).keys()),
    }
