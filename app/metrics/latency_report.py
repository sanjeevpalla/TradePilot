"""Latency report (HLD §10.0): processing stages against their budgets, source lag per source, and the
trader's whole chain to the entry with the price move each segment cost.

The chain of a live card is rebuilt from stored timestamps: the news item that caused the cluster version
the card was scored on (``published_at``, ``fetched_at``), the gatekeeper and research versions for that
item (``created_at``), the pipeline run (start and duration), the card (``sent_at``, ``seen_at``) and the
journal (``order_ts``, ``entry_fill_ts``). Processing stages count only runs started by news
(``new_cluster``); a card from a scheduled run waited for the candle close by design.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.models import (
    Candidate,
    Candle,
    EventClusterVersion,
    IngestRun,
    Journal,
    NewsItem,
    PipelineRun,
    TradeCard,
)
from app.db.repos import delivery as delivery_repo
from app.metrics import latency as lt

MINUTE = timedelta(minutes=1)
EXACT = ("exchange_exact", "feed")  # timestamps good enough to measure source lag


def _close_at(bars: list[Candle], t: datetime) -> float | None:
    """Close of the last 1-minute candle closed by ``t``."""
    ends = [b.ts + MINUTE for b in bars]
    i = bisect_right(ends, t)
    return bars[i - 1].c if i else None


async def chains(s: AsyncSession, since: datetime, with_prices: bool = True) -> list[dict]:
    """One chain per live card approved since ``since``."""
    stmt = (
        select(TradeCard, Candidate, PipelineRun, Journal)
        .join(Candidate, Candidate.id == TradeCard.candidate_id)
        .join(PipelineRun, PipelineRun.id == Candidate.run_id)
        .outerjoin(Journal, Journal.card_id == TradeCard.id)
        .where(TradeCard.replay_id.is_(None), TradeCard.approved_at >= since)
        .order_by(TradeCard.approved_at)
    )
    out = []
    for card, cand, run, jr in (await s.execute(stmt)).all():
        human = jr is not None and jr.taken and jr.source != "paper"  # paper fills say nothing of the trader
        c: dict = {
            "card_id": card.id, "symbol": card.symbol, "direction": card.direction, "trigger": run.trigger,
            "run_started_at": run.ts, "sent_at": card.sent_at, "seen_at": card.seen_at,
            "run_done_at": run.ts + timedelta(milliseconds=run.duration_ms) if run.duration_ms else None,
            "atr": (cand.technicals or {}).get("atr"), "taken": bool(human),
            "order_ts": jr.order_ts if human else None,
            "entry_fill_ts": jr.entry_fill_ts if human else None,
        }  # fmt: skip
        if cand.cluster_id is not None and cand.cluster_version is not None:
            v = await s.get(EventClusterVersion, (cand.cluster_id, cand.cluster_version))
            if v is not None:
                item = await s.get(NewsItem, v.trigger_item_id)
                rows = await s.scalars(
                    select(EventClusterVersion).where(
                        EventClusterVersion.cluster_id == v.cluster_id,
                        EventClusterVersion.trigger_item_id == v.trigger_item_id,
                    )
                )
                by_stage: dict[str, datetime] = {}
                for r in rows:
                    by_stage[r.stage] = min(by_stage.get(r.stage, r.created_at), r.created_at)
                c |= {"clustered_at": by_stage.get("gatekeeper"), "researched_at": by_stage.get("research")}
                if item is not None:
                    c |= {"published_at": item.published_at, "fetched_at": item.fetched_at,
                          "source": item.source, "ts_quality": item.ts_quality}  # fmt: skip
        if with_prices and c["taken"] and c.get("published_at") and c["entry_fill_ts"]:
            bars = list(
                await s.scalars(
                    select(Candle)
                    .where(
                        Candle.symbol == card.symbol,
                        Candle.interval == "1m",
                        Candle.ts >= c["published_at"] - MINUTE * 5,
                        Candle.ts <= c["entry_fill_ts"],
                    )
                    .order_by(Candle.ts)
                )
            )
            keys = ("published_at", "fetched_at", "sent_at", "seen_at", "order_ts", "entry_fill_ts")
            c["prices"] = {k: _close_at(bars, c[k]) for k in keys if c.get(k)}
        out.append(c)
    return out


async def source_lag(s: AsyncSession, since: datetime) -> list[dict]:
    """published_at → fetched_at per source, for items with exchange or feed timestamps that were published
    while the ingestor was running. An item published before the start of the ingest run that fetched it
    is a catch-up after downtime (or a feed's first listing), not a measure of the source."""
    run_start = (
        select(func.max(IngestRun.started_at))
        .where(IngestRun.started_at <= NewsItem.fetched_at)
        .correlate(NewsItem)
        .scalar_subquery()
    )
    lag = func.extract("epoch", NewsItem.fetched_at - NewsItem.published_at)
    live = NewsItem.published_at >= run_start
    stmt = (
        select(
            NewsItem.source,
            func.count().filter(live),
            func.count(),
            func.percentile_disc(0.5).within_group(lag).filter(live),
            func.percentile_disc(0.95).within_group(lag).filter(live),
        )
        .where(
            NewsItem.fetched_at >= since,
            NewsItem.ts_quality.in_(EXACT),
            NewsItem.published_at <= NewsItem.fetched_at,
        )
        .group_by(NewsItem.source)
        .order_by(func.count().filter(live).desc())
    )
    return [
        {"source": src, "n": n, "catch_up": total - n, "p50": _f(p50), "p95": _f(p95)}
        for src, n, total, p50, p95 in (await s.execute(stmt)).all()
    ]


def _f(x) -> float | None:
    return None if x is None else round(float(x), 1)


async def report(s: AsyncSession, cfg: AppConfig, now: datetime, days: int | None = None) -> dict:
    days = days or cfg.latency.report_days
    since = now - timedelta(days=days)
    cs = await chains(s, since)
    news = [c for c in cs if c["trigger"] == "new_cluster" and c.get("fetched_at")]
    taken = [c for c in cs if c["taken"]]
    delay = lt.trader_delay(await delivery_repo.fill_delays(s), cfg.latency)
    return {
        "days": days,
        "cards": len(cs),
        "news_cards": len(news),
        "taken": len(taken),
        "stages": lt.stage_report(news, cfg.latency),
        "by_source": lt.by_key(news, "source", "fetched_at", "sent_at", cfg.latency.budgets_s.get("total")),
        "source_lag": await source_lag(s, since),
        "segments": lt.segment_report(taken),
        "trader_delay": {
            "seconds": delay.seconds,
            "source": delay.source,
            "fills": delay.fills,
            "min_fills": cfg.latency.min_fills,
        },  # fmt: skip
    }


__all__ = ["chains", "report", "source_lag"]
