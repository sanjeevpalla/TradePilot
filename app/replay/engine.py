"""Replay past trading days through the same pipeline, point in time (Spec v2 §14.1 "full pipeline").

For each day the triggers are rebuilt from what was recorded: a run at every 5-minute candle close in
session (whole universe), and a scoped run when a stock cluster's Researcher assessment became available.
Every read inside a run is point in time at its ``ts``, exactly as live, so only news fetched by that
minute is used. Runs, candidates and cards carry the replay's id and never mix with live ones; cards are
tracked on 1-minute candles as the day goes (the stop-loss veto sees the replay's own stops), and every
candidate is priced after 15:15. Nothing is delivered and no LLM is called: the "Why" is the template.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import EventCluster, EventClusterVersion, PipelineRun, TradeCard
from app.db.repos import metrics as repo
from app.delivery.tracking import price_candidates, track_cards
from app.ingest.calendar import TradingCalendar
from app.metrics import service as metrics
from app.strategy.pipeline import run_pipeline

log = logging.getLogger("app.replay")

CANDLE_S = 300


def candle_closes(cfg: AppConfig, day: date) -> list[datetime]:
    """When each 5-minute candle of the session became usable (close + ingest delay)."""
    tz = ZoneInfo(cfg.timezone)
    open_ = datetime.combine(day, cfg.session.market_open, tz)
    close = datetime.combine(day, cfg.session.market_close, tz)
    delay = timedelta(seconds=cfg.market_data.candle_available_delay_s + 1)
    out, t = [], open_ + timedelta(seconds=CANDLE_S)
    while t <= close:
        out.append(t + delay)
        t += timedelta(seconds=CANDLE_S)
    return out


async def news_triggers(s: AsyncSession, cfg: AppConfig, day: date) -> list[tuple[datetime, set[str]]]:
    tz = ZoneInfo(cfg.timezone)
    start = datetime.combine(day, cfg.session.market_open, tz)
    end = datetime.combine(day, cfg.session.market_close, tz)
    stmt = (
        select(EventClusterVersion.available_at, EventCluster.symbols)
        .join(EventCluster, EventCluster.id == EventClusterVersion.cluster_id)
        .where(
            EventCluster.scope == "stock",
            EventClusterVersion.stage == "research",
            EventClusterVersion.available_at >= start,
            EventClusterVersion.available_at < end,
        )
    )
    return [(r[0], set(r[1] or [])) for r in (await s.execute(stmt)).all() if r[1]]


def schedule(
    closes: list[datetime], news: list[tuple[datetime, set[str]]]
) -> list[tuple[datetime, str, set[str] | None]]:
    """Runs in time order; news that lands before the next candle close but after the last one gets its own
    scoped run, merged with other news in the same second."""
    runs: dict[datetime, tuple[str, set[str] | None]] = {t: ("candle_close", None) for t in closes}
    for t, syms in news:
        t = t.replace(microsecond=0) + timedelta(seconds=1)
        kind, scope = runs.get(t, ("new_cluster", set()))
        if kind == "candle_close":
            continue  # the whole universe runs at that moment anyway
        runs[t] = ("new_cluster", (scope or set()) | syms)
    return [(t, k, sc) for t, (k, sc) in sorted(runs.items())]


async def replay_day(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    calendar: TradingCalendar,
    day: date,
    replay_id: int,
) -> tuple[int, int]:
    """Runs and cards of one replayed day."""
    async with sessions() as s:
        news = await news_triggers(s, cfg, day)
    runs = cards = 0
    for t, trigger, scope in schedule(candle_closes(cfg, day), news):
        await track_cards(sessions, cfg, day, t, replay_id)  # stops known by t count for the next run
        run = await run_pipeline(sessions, cfg, config_version, calendar, t, trigger, scope=scope,
                                 replay_id=replay_id)  # fmt: skip
        runs += 1
        cards += run.cards
    tz = ZoneInfo(cfg.timezone)
    end = datetime.combine(day, cfg.session.market_close, tz) + timedelta(minutes=5)
    await track_cards(sessions, cfg, day, end, replay_id)
    await price_candidates(sessions, cfg, day, end, replay_id)
    return runs, cards


async def reset(sessions: async_sessionmaker[AsyncSession], replay_id: int) -> None:
    """Remove a replay's rows (before a rerun after a crash)."""
    async with sessions.begin() as s:
        await s.execute(delete(TradeCard).where(TradeCard.replay_id == replay_id))
        await s.execute(delete(PipelineRun).where(PipelineRun.replay_id == replay_id))  # candidates cascade


async def run_replay(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    calendar: TradingCalendar,
    replay_id: int,
    now,
) -> str:
    """Run a queued (or claimed) replay to the end; returns its final status."""
    async with sessions() as s:
        rp = await repo.get_replay(s, replay_id)
        assert rp is not None
        start, end = rp.start_day, rp.end_day
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    days = [d for d in days if calendar.is_trading_day(d)]
    async with sessions.begin() as s:
        await repo.update_replay(
            s, replay_id, status="running", started_at=now(), days_total=len(days), days_done=0, runs=0,
            cards=0, config_version=config_version, error=None,
        )  # fmt: skip
    total_runs = total_cards = 0
    try:
        for i, d in enumerate(days, 1):
            async with sessions() as s:
                cur = await repo.get_replay(s, replay_id)
                if cur is None or cur.status == "cancelled":
                    return "cancelled"
            r, c = await replay_day(sessions, cfg, config_version, calendar, d, replay_id)
            total_runs, total_cards = total_runs + r, total_cards + c
            async with sessions.begin() as s:
                await repo.update_replay(s, replay_id, days_done=i, runs=total_runs, cards=total_cards)
            log.info(
                "replay day", extra={"replay_id": replay_id, "day": d.isoformat(), "runs": r, "cards": c}
            )
        async with sessions() as s:
            perf = await metrics.performance(s, cfg, start, end, replay_id)
        summary = {k: perf[k] for k in ("cards", "entered", "expired", "missed", "gates")} | {
            "performance": {k: v for k, v in perf["performance"].items() if k != "equity"},
            "point_in_time": perf["point_in_time"]
            | {"without": {k: v for k, v in perf["point_in_time"]["without"].items() if k != "equity"}},
        }
        async with sessions.begin() as s:
            await repo.update_replay(s, replay_id, status="done", finished_at=now(), summary=summary)
        return "done"
    except Exception as e:
        log.exception("replay failed", extra={"replay_id": replay_id})
        async with sessions.begin() as s:
            await repo.update_replay(s, replay_id, status="failed", finished_at=now(),
                                     error=f"{type(e).__name__}: {e}"[:2000])  # fmt: skip
        return "failed"
