"""System guard (HLD §11): live conditions under which no new card is issued.

Cards pause, as with the kill switch (candidates are still scored, priced and stored), while:
- Kite is not logged in (no session, or it expired);
- the live feed is down, or in session no candle has closed for ``guard.feed_stale_s``;
- no news source has polled successfully for ``guard.news_silent_min`` (technicals alone cannot make a card);
- there is no market bias for today yet (fail safe).

``pause_reasons`` is pure; ``system_pause`` reads the inputs from Redis and Postgres. Replays never use it:
their inputs are point in time, and a replayed day is judged on what was recorded.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.repos import intel as intel_repo
from app.ingest import service as ingest
from app.ingest.calendar import TradingCalendar
from app.ingest.market_data import CANDLE_STREAM


@dataclass
class GuardState:
    in_session: bool
    reasons: list[str] = field(default_factory=list)
    checked_at: datetime | None = None

    @property
    def reason(self) -> str | None:
        return "; ".join(self.reasons) if self.in_session and self.reasons else None


def pause_reasons(
    cfg: AppConfig,
    now: datetime,
    *,
    in_session: bool,
    kite_logged_in: bool,
    feed_status: str,
    feed_detail: str | None,
    last_candle_at: datetime | None,
    news_last_ok: list[datetime | None],
    bias_present: bool,
) -> list[str]:
    """Why cards should pause now (empty: they may be issued)."""
    g = cfg.guard
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    out: list[str] = []
    if not kite_logged_in:
        out.append("no Kite session: log in on the System page")
    if in_session:
        opened = datetime.combine(local.date(), cfg.session.market_open, tz)
        if kite_logged_in and feed_status == "down":
            out.append("live feed down" + (f" ({feed_detail})" if feed_detail else ""))
        elif kite_logged_in and now - opened > timedelta(seconds=g.feed_grace_s):
            age = None if last_candle_at is None else (now - last_candle_at).total_seconds()
            if age is None or age > g.feed_stale_s:
                since = "today" if age is None else f"for {age / 60:.0f} min"
                out.append(f"no candle closed {since}")
        oks = [t for t in news_last_ok if t is not None]
        silent = not oks or now - max(oks) > timedelta(minutes=g.news_silent_min)
        if silent:
            since = f"since {max(oks).astimezone(tz):%H:%M}" if oks else "today"
            out.append(f"no news source polled successfully {since}")
    if g.require_bias and not bias_present:
        out.append("no market bias for today yet")
    return out


async def last_candle_at(redis: Redis) -> datetime | None:
    """Time of the newest ``candle.closed`` event (the stream id is milliseconds since the epoch)."""
    with contextlib.suppress(Exception):
        last = await redis.xrevrange(CANDLE_STREAM, count=1)
        if last:
            ms = int(str(last[0][0]).split("-")[0])
            return datetime.fromtimestamp(ms / 1000, ZoneInfo("UTC"))
    return None


async def news_last_ok(redis: Redis, cfg: AppConfig) -> list[datetime | None]:
    out: list[datetime | None] = []
    for name in cfg.enabled_sources():
        v = None
        with contextlib.suppress(Exception):
            v = await redis.hget(f"health:{name}", "last_ok")
        try:
            out.append(datetime.fromisoformat(v) if v else None)
        except ValueError:
            out.append(None)
    return out


async def system_pause(
    session: AsyncSession, redis: Redis, cfg: AppConfig, calendar: TradingCalendar, now: datetime
) -> GuardState:
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    trading = calendar.is_trading_day(local.date())
    in_session = trading and cfg.session.market_open <= local.time() <= cfg.session.market_close
    if not trading:
        return GuardState(False, [], now)
    kite = await ingest.broker_status(session, "kite", now)
    feed = await ingest.feed_status(redis)
    bias = await intel_repo.bias_as_of(session, local.date(), now)
    reasons = pause_reasons(
        cfg, now, in_session=in_session, kite_logged_in=kite.valid, feed_status=str(feed.get("status")),
        feed_detail=feed.get("detail"), last_candle_at=await last_candle_at(redis),
        news_last_ok=await news_last_ok(redis, cfg), bias_present=bias is not None,
    )  # fmt: skip
    return GuardState(in_session, reasons, now)


__all__ = ["GuardState", "last_candle_at", "news_last_ok", "pause_reasons", "system_pause"]
