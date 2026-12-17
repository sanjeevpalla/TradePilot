"""Broker token check (HLD §11, §12).

A token is stored as valid until 06:00 IST the next day, but the broker can cancel it before that: Zerodha
is known to cancel some tokens made during its early-morning reset (before about 07:30 IST), and logging
out of Kite elsewhere can too. A cheap profile call proves the token still works:

- ``ok``: the broker answered; a refusal recorded earlier is cleared.
- ``rejected``: the broker refused the token (recorded on the stored row: alerts, System page, card guard).
- ``error``: no answer (network, broker down): nothing is recorded, the next check tries again.
- ``none``: no stored token to check.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time

from app.core.clock import IST
from app.core.config import AppConfig, Settings
from app.ingest.fyers import FyersError, FyersRest, FyersTokenError
from app.ingest.kite import KiteError, KiteRest, KiteTokenError
from app.ingest.sessions import SessionStore

log = logging.getLogger(__name__)

RESET_AT = time(6, 0)  # Zerodha's daily token reset (IST)
PROVEN_AFTER = time(
    9, 15
)  # a token that still works at the open survived the reset (2026-12-16: refused at 09:00)


@dataclass(frozen=True)
class CheckResult:
    broker: str
    status: str  # ok / rejected / error / none
    detail: str | None = None


def early_login(at: datetime, safe_after: time) -> bool:
    """A Kite login made during the morning reset window, when Zerodha may still cancel it."""
    t = at.astimezone(IST).time()
    return RESET_AT <= t < safe_after


def early_risk(
    obtained_at: datetime, safe_after: time, checked_at: datetime | None, rejected_at: datetime | None
) -> bool:
    """Warn about an early login until a check at or after the open (same day) found the token working."""
    if not early_login(obtained_at, safe_after):
        return False
    if checked_at is None or rejected_at is not None:
        return True
    login, check = obtained_at.astimezone(IST), checked_at.astimezone(IST)
    return not (check.date() == login.date() and check.time() >= PROVEN_AFTER)


async def check_token(
    store: SessionStore, settings: Settings, cfg: AppConfig, broker: str, now: datetime
) -> CheckResult:
    sess = await store.load(broker, now)
    if sess is None:
        return CheckResult(broker, "none")
    try:
        if broker == "kite":
            kite = KiteRest(cfg.kite, settings.kite_api_key, sess.access_token)
            try:
                await kite.profile()
            finally:
                await kite.aclose()
        else:
            fy = FyersRest(cfg.fyers, settings.fyers_client_id, sess.access_token)
            try:
                await fy.profile()
            finally:
                await fy.aclose()
    except (KiteTokenError, FyersTokenError) as e:
        detail = str(e)[:200]
        await store.record_check(sess.session_id, now, True, detail)
        log.warning("broker token rejected", extra={"broker": broker, "error": detail})
        return CheckResult(broker, "rejected", detail)
    except (KiteError, FyersError) as e:
        log.warning("broker token check: no answer", extra={"broker": broker, "error": str(e)[:200]})
        return CheckResult(broker, "error", str(e)[:200])
    await store.record_check(sess.session_id, now, False)
    return CheckResult(broker, "ok")


async def mark_rejected(store: SessionStore, session_id: int | None, now: datetime, detail: str) -> None:
    """The live feed was refused: record it at once rather than waiting for the next check."""
    try:
        await store.record_check(session_id, now, True, detail[:200])
    except Exception as e:  # the feed keeps retrying regardless
        log.warning("could not record the token refusal", extra={"error": str(e)[:200]})
