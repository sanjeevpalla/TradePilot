"""System alerts for Telegram (HLD §5.6, §12): sent on a transition only (bad, then recovered).

Checked once a minute by the delivery worker:
- a news source or dataset stale;
- the Kite live feed down during market hours;
- Kite not logged in at ``kite_login_check_at`` (09:00) on a trading day;
- a worker heartbeat lost (gatekeeper, Researcher, Global Analyst, strategy);
- No-Trade Day: the market bias is risk-off at ``no_trade_day_at`` (09:20).
"""

from __future__ import annotations

import contextlib
import html
from datetime import datetime, time

from redis.asyncio import Redis

BAD_KEY = "tg:bad"  # Redis hash: problem key -> text, the problems already announced


def problems(
    *,
    sources: list[dict],
    feed: dict,
    kite_logged_in: bool,
    workers: dict[str, str],
    local: datetime,
    trading_day: bool,
    market_open: time,
    market_close: time,
    kite_check_at: time,
) -> dict[str, str]:
    """Problem key -> message, for what is wrong now."""
    out: dict[str, str] = {}
    for s in sources:
        if s.get("status") == "stale":
            out[f"source:{s['name']}"] = f"source <b>{html.escape(s['name'])}</b> is stale" + (
                f": {html.escape(str(s['last_error']))[:200]}" if s.get("last_error") else ""
            )
    in_session = trading_day and market_open <= local.time() <= market_close
    if in_session and feed.get("status") == "down":
        out["feed:kite"] = "Kite live feed is <b>down</b>" + (
            f": {html.escape(str(feed['detail']))[:200]}" if feed.get("detail") else ""
        )
    if trading_day and kite_check_at <= local.time() <= market_close and not kite_logged_in:
        out["broker:kite"] = "Kite is <b>not logged in</b>: open the dashboard and log in (System page)"
    for name, st in workers.items():
        if st == "down":
            out[f"worker:{name}"] = f"{html.escape(name)} worker is <b>down</b> (no heartbeat)"
    return out


async def transitions(redis: Redis, now_bad: dict[str, str]) -> list[str]:
    """Messages for problems that started or ended since the last check."""
    try:
        before = await redis.hgetall(BAD_KEY)
    except Exception:
        return []
    msgs = [f"⚠️ {text}" for k, text in now_bad.items() if k not in before]
    msgs += [f"✅ recovered: {text}" for k, text in before.items() if k not in now_bad]
    with contextlib.suppress(Exception):
        pipe = redis.pipeline()
        pipe.delete(BAD_KEY)
        if now_bad:
            pipe.hset(BAD_KEY, mapping=now_bad)
        await pipe.execute()
    return msgs


def no_trade_day_text(reasons: list[str] | None) -> str:
    why = "; ".join(html.escape(r) for r in reasons or []) or "risk-off market"
    return f"🛑 <b>No-Trade Day</b>: market bias is risk-off ({why}). No new cards today."


__all__ = ["BAD_KEY", "no_trade_day_text", "problems", "transitions"]
