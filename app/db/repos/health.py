"""Queries behind the system alerts (HLD §11) and the Prometheus export (HLD §10): timestamp quality per
source, LLM output quality, LLM calls, pipeline runs and cards."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from sqlalchemy import Integer, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import EventClusterVersion, LlmCall, NewsItem, PipelineRun, TradeCard


async def inferred_by_source(
    session: AsyncSession, since: datetime, until: datetime | None = None
) -> dict[str, tuple[int, int]]:
    """source -> (items fetched in [since, until), of which with an inferred timestamp)."""
    inferred = func.sum(case((NewsItem.ts_quality == "inferred", 1), else_=0)).cast(Integer)
    stmt = (
        select(NewsItem.source, func.count(), inferred)
        .where(NewsItem.fetched_at >= ensure_utc(since))
        .where(NewsItem.fetched_at < ensure_utc(until) if until is not None else True)
        .group_by(NewsItem.source)
    )
    return {src: (int(n), int(k or 0)) for src, n, k in (await session.execute(stmt)).all()}


@dataclass(frozen=True)
class LlmRates:
    n: int
    fact_fail: float  # share of researched versions with a fact dropped by the grounding check
    disagree: float  # share where FinBERT and the LLM disagree on direction (of those with both)
    compared: int = 0  # versions with both directions: what ``disagree`` is measured on


def _rates(rows: list[tuple[int, bool | None]]) -> LlmRates:
    n = len(rows)
    both = [a for _, a in rows if a is not None]
    return LlmRates(
        n,
        sum(1 for d, _ in rows if d > 0) / n if n else 0.0,
        sum(1 for a in both if not a) / len(both) if both else 0.0,
        len(both),
    )


async def llm_rates(
    session: AsyncSession, now: datetime, window: int, days: int
) -> tuple[LlmRates, LlmRates]:
    """(the recent window, all researched versions in the last ``days``).

    Recent: fact-check failures over the last ``window`` researched cluster versions; FinBERT-LLM
    disagreement over the last ``window`` versions that have both directions. Most versions have only
    one (no LLM reading, a skipped type, FinBERT neutral...): the last 100 versions held as few as 15
    comparisons, too few for a rate, and the alert flapped on noise."""
    base = select(EventClusterVersion.facts_dropped, EventClusterVersion.model_agreement).where(
        EventClusterVersion.stage == "research"
    )
    newest = EventClusterVersion.created_at.desc()
    recent = _rates([tuple(r) for r in (await session.execute(base.order_by(newest).limit(window))).all()])
    compared = await session.execute(
        base.where(EventClusterVersion.model_agreement.is_not(None)).order_by(newest).limit(window)
    )
    both = _rates([tuple(r) for r in compared.all()])
    month = await session.execute(
        base.where(EventClusterVersion.created_at >= ensure_utc(now) - timedelta(days=days))
    )
    return replace(recent, disagree=both.disagree, compared=both.compared), _rates(
        [tuple(r) for r in month.all()]
    )


async def llm_calls(
    session: AsyncSession, since: datetime
) -> list[tuple[str, str, int, float, float | None]]:
    """(task, status, calls, cost in USD, p95 latency ms) since ``since``."""
    p95 = func.percentile_cont(0.95).within_group(LlmCall.latency_ms)
    stmt = (
        select(
            LlmCall.task, LlmCall.status, func.count(), func.coalesce(func.sum(LlmCall.cost_usd), 0.0), p95
        )
        .where(LlmCall.ts >= ensure_utc(since))
        .group_by(LlmCall.task, LlmCall.status)
    )
    return [
        (t, st, int(n), float(c), None if q is None else float(q))
        for t, st, n, c, q in await session.execute(stmt)
    ]


async def pipeline_runs(
    session: AsyncSession, day: date
) -> tuple[dict[str, int], float | None, float | None]:
    """Live runs of ``day``: count per status, p50 and p95 duration in ms."""
    live = (PipelineRun.trading_day == day, PipelineRun.replay_id.is_(None))
    counts = dict((await session.execute(
        select(PipelineRun.status, func.count()).where(*live).group_by(PipelineRun.status)
    )).all())  # fmt: skip
    q = (
        await session.execute(
            select(
                func.percentile_cont(0.5).within_group(PipelineRun.duration_ms),
                func.percentile_cont(0.95).within_group(PipelineRun.duration_ms),
            ).where(*live, PipelineRun.status == "done")
        )
    ).one()
    return {k: int(v) for k, v in counts.items()}, q[0], q[1]


async def cards_by_status(session: AsyncSession, day: date) -> dict[str, int]:
    stmt = (
        select(TradeCard.status, func.count())
        .where(TradeCard.trading_day == day, TradeCard.replay_id.is_(None))
        .group_by(TradeCard.status)
    )
    return {k: int(v) for k, v in (await session.execute(stmt)).all()}


__all__ = ["LlmRates", "cards_by_status", "inferred_by_source", "llm_calls", "llm_rates", "pipeline_runs"]


LLM_DOWN_STATUSES = ("error", "timeout")


async def llm_failing(session: AsyncSession, t: datetime, window: timedelta) -> LlmCall | None:
    """The latest LLM call in (t - window, t] when it failed with an error or a timeout (the provider is
    down, HLD §11); None when it succeeded, refused or returned bad output, or there was no call."""
    t = ensure_utc(t)
    last = await session.scalar(
        select(LlmCall).where(LlmCall.ts > t - window, LlmCall.ts <= t).order_by(LlmCall.ts.desc()).limit(1)
    )
    return last if last is not None and last.status in LLM_DOWN_STATUSES else None
