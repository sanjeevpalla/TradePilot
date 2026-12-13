"""Read side of the strategy layer for the API."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.repos import strategy as repo
from app.strategy.worker import HEARTBEAT_KEY

HEARTBEAT_STALE_S = 60


async def status(session: AsyncSession, redis: Redis, cfg: AppConfig, now: datetime) -> dict[str, Any]:
    beat = await redis.get(HEARTBEAT_KEY)
    beat_at = datetime.fromtimestamp(int(beat), now.tzinfo) if beat else None
    running = beat_at is not None and (now - beat_at).total_seconds() < HEARTBEAT_STALE_S
    day = now.astimezone(ZoneInfo(cfg.timezone)).date()
    runs = await repo.runs(session, day)
    cards = await repo.cards_as_of(session, day, now)
    return {
        "status": "ok" if running else ("down" if beat_at else "unknown"),
        "heartbeat_at": beat_at,
        "last_run_at": runs[0].ts if runs else None,
        "last_run_status": runs[0].status if runs else None,
        "runs_today": len(runs),
        "cards_today": len(cards),
    }
