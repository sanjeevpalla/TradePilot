"""Broker login shared by the dashboard and the CLI (HLD §11, §12).

Login stays manual: the trader signs in on the broker's own page, and TradePilot never sees or stores the
password or TOTP. The broker then redirects to the app's redirect URL with a one-time code, which is
exchanged here for the day's access token and stored encrypted.

The dashboard flow carries a one-time ``state`` (kept in Redis for 10 minutes) through the broker and back,
so a redirect that the dashboard did not start is refused (login CSRF).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig, Settings
from app.ingest.broker_check import early_login
from app.ingest.fyers import FyersRest, fyers_auth_url
from app.ingest.kite import KiteRest, kite_login_url
from app.ingest.sessions import SessionStore, TokenCipher

BROKERS = ("kite", "fyers")
CODE_PARAM = {"kite": "request_token", "fyers": "auth_code"}
STATE_TTL_S = 600


def early_login_note(cfg: AppConfig) -> str:
    return (
        f"Logged in before {cfg.guard.kite_safe_login_after:%H:%M} IST: Zerodha sometimes cancels tokens "
        "made during its 06:00 reset. TradePilot checks the token every "
        f"{cfg.guard.broker_check_every_min:g} min and alerts on Telegram if it stops working; "
        f"logging in again after {cfg.guard.kite_safe_login_after:%H:%M} avoids it."
    )


class BrokerLoginError(Exception):
    """A login that cannot start or complete; the message is safe to show to the trader."""


@dataclass(frozen=True)
class LoginResult:
    broker: str
    user_id: str | None
    expires_at: datetime
    early: bool = False  # Kite login during Zerodha's morning reset window: it may be cancelled later


def missing_settings(settings: Settings, broker: str) -> list[str]:
    need = {
        "kite": [
            ("TP_KITE_API_KEY", settings.kite_api_key),
            ("TP_KITE_API_SECRET", settings.kite_api_secret.get_secret_value()),
        ],
        "fyers": [
            ("TP_FYERS_CLIENT_ID", settings.fyers_client_id),
            ("TP_FYERS_SECRET_KEY", settings.fyers_secret_key.get_secret_value()),
        ],
    }[broker]
    need.append(("TP_TOKEN_KEY", settings.token_key.get_secret_value()))
    return [name for name, value in need if not value]


def _check(settings: Settings, broker: str) -> None:
    if broker not in BROKERS:
        raise BrokerLoginError(f"unknown broker {broker!r}")
    missing = missing_settings(settings, broker)
    if missing:
        raise BrokerLoginError(f"Set {', '.join(missing)} in .env and restart the api container.")


def login_url(settings: Settings, cfg: AppConfig, broker: str, state: str | None = None) -> str:
    _check(settings, broker)
    if broker == "kite":
        return kite_login_url(cfg.kite, settings.kite_api_key, {"state": state} if state else None)
    return fyers_auth_url(
        cfg.fyers, settings.fyers_client_id, settings.fyers_redirect_uri, state or secrets.token_urlsafe(16)
    )


async def exchange(
    settings: Settings,
    cfg: AppConfig,
    sessions: async_sessionmaker[AsyncSession],
    broker: str,
    code: str,
    now: datetime,
) -> LoginResult:
    """Trade the one-time code for an access token, prove it works, and store it encrypted."""
    _check(settings, broker)
    if broker == "kite":
        kite = KiteRest(cfg.kite, settings.kite_api_key)
        try:
            data = await kite.create_session(code, settings.kite_api_secret.get_secret_value())
            token, user = data["access_token"], data.get("user_id")
            await kite.profile()  # proves the token works
        finally:
            await kite.aclose()
    else:
        fy = FyersRest(cfg.fyers, settings.fyers_client_id)
        try:
            token = await fy.validate_authcode(code, settings.fyers_secret_key.get_secret_value())
            user = (await fy.profile()).get("fy_id")
        finally:
            await fy.aclose()
    store = SessionStore(sessions, TokenCipher(settings.token_key.get_secret_value()))
    expires = await store.save(broker, token, user, now)
    early = broker == "kite" and early_login(now, cfg.guard.kite_safe_login_after)
    return LoginResult(broker, user, expires, early)


async def start(redis: Redis, settings: Settings, cfg: AppConfig, broker: str) -> str:
    """Dashboard flow, step 1: the broker login URL carrying a fresh one-time state."""
    _check(settings, broker)
    state = secrets.token_urlsafe(24)
    await redis.set(f"broker_login:{state}", broker, ex=STATE_TTL_S)
    return login_url(settings, cfg, broker, state)


async def finish(
    redis: Redis,
    settings: Settings,
    cfg: AppConfig,
    sessions: async_sessionmaker[AsyncSession],
    broker: str,
    params: dict[str, str],
    now: datetime,
) -> LoginResult:
    """Dashboard flow, step 2: the broker's redirect. The state is single use."""
    state = params.get("state")
    if not state or await redis.getdel(f"broker_login:{state}") != broker:
        raise BrokerLoginError("This login was not started from the dashboard or has expired. Try again.")
    code = params.get(CODE_PARAM.get(broker, ""))
    if not code:
        raise BrokerLoginError(f"{broker} did not return a login code (login cancelled?).")
    return await exchange(settings, cfg, sessions, broker, code, now)
