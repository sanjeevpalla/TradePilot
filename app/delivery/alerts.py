"""System alerts for Telegram (HLD §5.6, §12): sent on a transition only (bad, then recovered).

Checked once a minute by the delivery worker:
- a news source or dataset stale;
- the Kite live feed down during market hours;
- Kite not logged in at ``kite_login_check_at`` (09:00) on a trading day;
- a worker heartbeat lost (gatekeeper, Researcher, Global Analyst, strategy);
- No-Trade Day: the market bias is risk-off at ``no_trade_day_at`` (09:20).

Failure handling (HLD §11, milestone 12), from ``health_problems``:
- cards paused by the system guard (no Kite session, feed down, news silent, no market bias);
- live pipeline runs failing (``guard.pipeline_fail_alert`` in a row);
- clock drift over ``guard.clock_drift_s`` (SNTP);
- a source with more than ``guard.inferred_ts_pct`` % of today's items on an inferred timestamp, when it
  was below that over the previous ``guard.inferred_ts_base_days`` (some sources only give a date);
- LLM output quality: fact-check failures or FinBERT-LLM disagreement over the last ``guard.llm_window``
  researched clusters at twice their 30-day average;
- the database unreachable.
Each is announced once when it starts and once when it ends.
"""

from __future__ import annotations

import contextlib
import html
from datetime import datetime, time, timedelta

from redis.asyncio import Redis

from app.core.config import GuardConfig
from app.db.repos.health import LlmRates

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
        out["feed:kite"] = "Live feed is <b>down</b>" + (
            f": {html.escape(str(feed['detail']))[:200]}" if feed.get("detail") else ""
        )
    elif in_session and feed.get("source") == "fyers":
        out["feed:backup"] = (
            "Kite live feed is down: running on the <b>Fyers backup</b> (news stocks only; "
            "cards for other stocks wait for Kite)"
        )
    if trading_day and kite_check_at <= local.time() <= market_close and not kite_logged_in:
        out["broker:kite"] = "Kite is <b>not logged in</b>: open the dashboard and log in (System page)"
    for name, st in workers.items():
        if st == "down":
            out[f"worker:{name}"] = f"{html.escape(name)} worker is <b>down</b> (no heartbeat)"
    return out


def health_problems(
    g: GuardConfig,
    *,
    guard: list[str] | None = None,
    in_session: bool = False,
    failed_runs: int = 0,
    clock_offset: float | None = None,
    inferred: dict[str, tuple[int, int]] | None = None,
    inferred_base: dict[str, tuple[int, int]] | None = None,
    llm: tuple[LlmRates, LlmRates] | None = None,
    db_error: str | None = None,
) -> dict[str, str]:
    out: dict[str, str] = {}
    if db_error:
        out["db"] = f"database <b>unreachable</b>: {html.escape(db_error)[:200]}. No cards are issued"
    if in_session and guard:
        out["guard:cards"] = "New cards <b>paused</b>: " + html.escape("; ".join(guard))
    if failed_runs >= g.pipeline_fail_alert:
        out["pipeline:failing"] = f"the last {failed_runs} pipeline runs <b>failed</b> (see the worker log)"
    if clock_offset is not None and abs(clock_offset) > g.clock_drift_s:
        side = "behind" if clock_offset > 0 else "ahead"
        out["clock:drift"] = f"system clock is <b>{abs(clock_offset):.1f} s {side}</b> ({g.ntp_server})"
    for src, (n, k) in sorted((inferred or {}).items()):
        bn, bk = (inferred_base or {}).get(src, (0, 0))
        usual = bn >= g.inferred_ts_min_items and bk / bn * 100 > g.inferred_ts_pct  # inferred by design
        if n >= g.inferred_ts_min_items and k / n * 100 > g.inferred_ts_pct and not usual:
            out[f"ts:{src}"] = (
                f"source <b>{html.escape(src)}</b>: {k} of {n} items today without a usable timestamp "
                f"({k / n:.0%})"
            )
    if llm is not None:
        recent, base = llm
        if recent.n >= g.llm_window // 2 and base.n >= g.llm_window:
            for key, label, now_r, avg in (
                ("llm:fact_check", "fact-check failures", recent.fact_fail, base.fact_fail),
                ("llm:disagree", "FinBERT-LLM direction disagreement", recent.disagree, base.disagree),
            ):
                if now_r >= g.llm_min_rate and now_r >= g.llm_ratio * avg:
                    out[key] = (
                        f"LLM quality: {label} {now_r:.0%} over the last {recent.n} clusters vs "
                        f"{avg:.0%} over {g.llm_baseline_days} days (check for a provider change)"
                    )
    return out


def special_session_problems(specials) -> dict[str, str]:
    """Upcoming special sessions marked by NSE without configured times: the feed cannot record them."""
    return {
        f"calendar:special:{sp.date}": (
            f"special session on <b>{sp.date:%d %b %Y}</b> ({html.escape(sp.description or 'NSE')}) "
            "has no times: "
            "add them to calendar.special_sessions in config/tradepilot.yaml (from NSE's circular)"
        )
        for sp in specials
        if sp.open is None or sp.close is None
    }


def event_calendar_problems(events, now, warn_days: int) -> dict[str, str]:
    """Veto 5 knows only the configured macro events: alert when none is due in the next `warn_days`."""
    horizon = now + timedelta(days=warn_days)
    if any(e.end >= now and e.at <= horizon for e in events):
        return {}
    return {
        "vetoes:events": (
            f"no RBI policy or Budget date in the next {warn_days} days: "
            "add the next ones to vetoes.event_windows in config/tradepilot.yaml "
            "(veto 5 blocks cards around them)"
        )
    }


def kite_reminder_text(dashboard_url: str) -> str:
    return (
        "🔑 Kite is <b>not logged in</b> yet: no cards without a session. Log in on the System page: "
        f"{html.escape(dashboard_url)}/system"
    )


def gap_text(symbol: str, reason: str) -> str:
    return f"⚠️ <b>{html.escape(symbol)}</b>: {html.escape(reason)}"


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


__all__ = [
    "BAD_KEY", "event_calendar_problems", "gap_text", "health_problems", "kite_reminder_text",
    "no_trade_day_text", "problems", "special_session_problems", "transitions",
]  # fmt: skip
