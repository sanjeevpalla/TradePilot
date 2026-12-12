from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import COOKIE, LoginThrottle, verify
from app.core.clock import Clock
from app.core.config import AppConfig, LoadedConfig, Settings
from app.ingest.calendar import TradingCalendar


@dataclass
class AppState:
    settings: Settings
    loaded: LoadedConfig
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis
    clock: Clock
    calendar: TradingCalendar
    throttle: LoginThrottle

    @property
    def cfg(self) -> AppConfig:
        return self.loaded.config


def state(request: Request) -> AppState:
    return request.app.state.tp


async def db(st: AppState = Depends(state)) -> AsyncIterator[AsyncSession]:
    async with st.sessions() as s:
        yield s


def require_user(request: Request, st: AppState = Depends(state)) -> None:
    if not verify(request.cookies.get(COOKIE), st.settings.api_secret.get_secret_value()):
        raise HTTPException(status_code=401, detail="Sign in required")
