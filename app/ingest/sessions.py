"""Broker access tokens, encrypted at rest with Fernet (HLD §12).

Both Kite and Fyers tokens are treated as valid until 06:00 IST on the day after login (Kite's documented
expiry); the stream also re-checks validity with a profile call, so an early expiry is detected.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST
from app.db.repos import market as market_repo


class TokenCipher:
    def __init__(self, key: str):
        if not key:
            raise ValueError(
                "TP_TOKEN_KEY is not set; generate one: uv run python -m app.ingest.login genkey"
            )
        self._f = Fernet(key.encode())

    def encrypt(self, token: str) -> str:
        return self._f.encrypt(token.encode()).decode()

    def decrypt(self, blob: str) -> str:
        try:
            return self._f.decrypt(blob.encode()).decode()
        except InvalidToken as e:
            raise ValueError("stored token cannot be decrypted with TP_TOKEN_KEY") from e


def next_6am_ist(t: datetime) -> datetime:
    local = t.astimezone(IST)
    six = local.replace(hour=6, minute=0, second=0, microsecond=0)
    return six if local < six else six + timedelta(days=1)


@dataclass(frozen=True)
class ValidSession:
    access_token: str
    user_id: str | None
    expires_at: datetime


class SessionStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], cipher: TokenCipher):
        self._sessions = sessions
        self._cipher = cipher

    async def save(self, broker: str, token: str, user_id: str | None, now: datetime) -> datetime:
        expires = next_6am_ist(now)
        async with self._sessions.begin() as s:
            await market_repo.save_broker_session(
                s, broker, self._cipher.encrypt(token), user_id, now, expires
            )
        return expires

    async def load(self, broker: str, now: datetime) -> ValidSession | None:
        async with self._sessions() as s:
            row = await market_repo.latest_broker_session(s, broker, now)
        if row is None:
            return None
        return ValidSession(self._cipher.decrypt(row.access_token_enc), row.user_id, row.expires_at)
