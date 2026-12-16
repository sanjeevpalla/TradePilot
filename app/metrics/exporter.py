"""Prometheus export (HLD §10 observability): the system's state as gauges, built fresh on each scrape.

Everything is read from where it already lives (Redis health hashes and heartbeats, Postgres runs, cards
and ``llm_call``), so no process has to keep counters and a restart loses nothing. Served by the API at
``/metrics`` on the internal network only (nginx does not proxy it). The latency stages are the costliest
part and are cached for ``LATENCY_TTL_S``.
"""

from __future__ import annotations

import contextlib
import time as _time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from prometheus_client import CollectorRegistry, Gauge, generate_latest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig, Settings
from app.db.repos import health as health_repo
from app.ingest import service as ingest
from app.ingest.calendar import TradingCalendar
from app.metrics import latency_report
from app.metrics.service import pause_reason
from app.strategy.guard import last_candle_at, system_pause

LATENCY_TTL_S = 300
WORKERS = ("gatekeeper", "researcher", "global_analyst", "strategy", "delivery")
CLOCK_KEY = "clock:offset"  # written by the delivery worker's clock check
SOURCE_STATUS = ("ok", "failing", "stale", "unknown", "disabled", "needs key")

_latency_cache: dict[str, tuple[float, list[dict]]] = {}


def _age(now: datetime, t: datetime | str | None) -> float | None:
    if t is None or t == "":
        return None
    if isinstance(t, str):
        try:
            t = datetime.fromisoformat(t)
        except ValueError:
            return None
    return max(0.0, (now - t).total_seconds())


async def _stages(session: AsyncSession, cfg: AppConfig, now: datetime) -> list[dict]:
    hit = _latency_cache.get("stages")
    if hit is not None and _time.monotonic() - hit[0] < LATENCY_TTL_S:
        return hit[1]
    stages = (await latency_report.report(session, cfg, now, days=1))["stages"]
    _latency_cache["stages"] = (_time.monotonic(), stages)
    return stages


async def render(
    session: AsyncSession, redis: Redis, cfg: AppConfig, settings: Settings, calendar: TradingCalendar,
    now: datetime,
) -> bytes:  # fmt: skip
    reg = CollectorRegistry()

    def g(name: str, doc: str, labels: tuple[str, ...] = ()) -> Gauge:
        return Gauge(name, doc, labels, registry=reg)

    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    day = local.date()

    # -- system ------------------------------------------------------------------------------------------
    trading = calendar.is_trading_day(day)
    in_session = trading and cfg.session.market_open <= local.time() <= cfg.session.market_close
    g("tp_trading_day", "1 on an NSE trading day").set(int(trading))
    g("tp_in_session", "1 during market hours on a trading day").set(int(in_session))

    src_status = g(
        "tp_source_status",
        "News source or dataset status (1 for the current one)",
        ("source", "kind", "status"),
    )
    src_fail = g("tp_source_failures", "Consecutive failed polls", ("source", "kind"))
    src_age = g("tp_source_last_ok_age_seconds", "Seconds since the last successful poll", ("source", "kind"))
    for s in await ingest.source_health(redis, cfg, settings):
        kind = str(s.get("source_type") or s.get("kind") or "")
        for st in SOURCE_STATUS:
            src_status.labels(s["name"], kind, st).set(int(s["status"] == st))
        src_fail.labels(s["name"], kind).set(s.get("failures") or 0)
        age = _age(now, s.get("last_ok"))
        if age is not None:
            src_age.labels(s["name"], kind).set(age)

    feed = await ingest.feed_status(redis)
    g("tp_feed_up", "Kite live feed up (1) or not (0)").set(int(feed.get("status") == "up"))
    last = await last_candle_at(redis)
    if last is not None:
        g("tp_last_candle_age_seconds", "Seconds since the newest closed candle").set(_age(now, last) or 0)
    kite = await ingest.broker_status(session, "kite", now)
    g("tp_kite_session_valid", "A valid Kite session is stored").set(int(kite.valid))

    beats = g(
        "tp_worker_heartbeat_age_seconds", "Seconds since the worker loop's last heartbeat", ("worker",)
    )
    for name in WORKERS:
        with contextlib.suppress(Exception):
            v = await redis.get(f"worker:{name}")
            if v:
                beats.labels(name).set(max(0.0, now.timestamp() - int(v)))

    with contextlib.suppress(Exception):
        off = await redis.hgetall(CLOCK_KEY)
        if off.get("offset"):
            g("tp_clock_offset_seconds", "Local clock offset to NTP (positive: behind)").set(
                float(off["offset"])
            )

    backup = ingest.backup_status(settings, now)
    g("tp_backup_ok", "Last nightly backup good and fresh").set(int(backup["status"] == "ok"))
    g("tp_backup_offsite_ok", "Last off-site copy good and fresh (off: not set up)").set(
        int(backup["offsite"]["status"] == "ok")
    )
    if backup["last_ok_at"] is not None:
        g("tp_backup_age_seconds", "Seconds since the last good backup").set(
            _age(now, backup["last_ok_at"]) or 0
        )

    # -- cards and pipeline ------------------------------------------------------------------------------
    guard = await system_pause(session, redis, cfg, calendar, now)
    g("tp_guard_paused", "System guard pauses new cards (HLD §11)").set(int(guard.reason is not None))
    g("tp_guard_reasons", "Reasons the guard would pause cards now").set(len(guard.reasons))
    g("tp_kill_switch_paused", "Kill switch pauses new cards (HLD §10.2)").set(
        int(await pause_reason(session) is not None)
    )

    counts, p50, p95 = await health_repo.pipeline_runs(session, day)
    runs = g("tp_pipeline_runs_today", "Live pipeline runs today", ("status",))
    for st in ("done", "failed", "running"):
        runs.labels(st).set(counts.get(st, 0))
    dur = g("tp_pipeline_duration_ms", "Live run duration today", ("quantile",))
    for q, v in (("0.5", p50), ("0.95", p95)):
        if v is not None:
            dur.labels(q).set(v)
    cards = g("tp_cards_today", "Live trade cards today by status", ("status",))
    for st, n in (await health_repo.cards_by_status(session, day)).items():
        cards.labels(st).set(n)

    stage_p95 = g("tp_latency_stage_p95_seconds", "p95 per processing stage over the last day", ("stage",))
    stage_budget = g(
        "tp_latency_stage_budget_seconds", "p95 budget per stage (latency.budgets_s)", ("stage",)
    )
    for st in await _stages(session, cfg, now):
        if st.get("p95") is not None:
            stage_p95.labels(st["stage"]).set(st["p95"])
        if st.get("budget_s") is not None:
            stage_budget.labels(st["stage"]).set(st["budget_s"])

    # -- LLM (traces themselves are in llm_call; Grafana reads them from Postgres) -------------------------
    calls = g("tp_llm_calls_24h", "LLM calls in the last 24 h", ("task", "status"))
    cost = g("tp_llm_cost_usd_24h", "LLM cost in USD in the last 24 h", ("task",))
    lat = g("tp_llm_latency_p95_ms_24h", "p95 LLM call latency in the last 24 h", ("task", "status"))
    spent: dict[str, float] = {}
    for task, status, n, usd, q in await health_repo.llm_calls(session, now - timedelta(hours=24)):
        calls.labels(task, status).set(n)
        spent[task] = spent.get(task, 0.0) + usd
        if q is not None:
            lat.labels(task, status).set(q)
    for task, usd in spent.items():
        cost.labels(task).set(usd)

    return generate_latest(reg)


__all__ = ["CLOCK_KEY", "render"]
