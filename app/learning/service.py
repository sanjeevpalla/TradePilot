"""Card reviews (HLD §10.3): build the facts of each closed card, guess the cause, ask the LLM for a draft."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import Candidate, Journal, TradeCard
from app.db.repos import delivery as delivery_repo
from app.db.repos import learning as repo
from app.learning.reviews import CardInfo, Fill, facts, kind_of, measure, suggest
from app.llm.client import LlmClient
from app.llm.tasks import draft_card_review

log = logging.getLogger("app.learning")
NIFTY = "NIFTY"


def card_info(c: TradeCard, cand: Candidate | None, headline: str | None) -> CardInfo:
    assert c.triggered_at and c.closed_at and c.theoretical_r is not None
    return CardInfo(
        c.symbol, c.direction, c.setup, c.entry_low, c.entry_high, c.sl, c.r, tuple(c.targets), c.targets_hit,
        c.status, c.theoretical_r, c.approved_at, c.triggered_at, c.closed_at, c.s, c.t, c.score,
        c.evidence_grade, c.late, c.bias_label, c.regime, cand.reaction if cand else None, headline,
    )  # fmt: skip


async def review_inputs(s: AsyncSession, cfg: AppConfig, c: TradeCard) -> tuple[CardInfo, dict]:
    cand = await s.get(Candidate, c.candidate_id)
    head = await delivery_repo.headline(s, cand.cluster_id, cand.cluster_version) if cand else None
    info = card_info(c, cand, head)
    end = info.closed_at + timedelta(minutes=1)
    delay = cfg.market_data.candle_available_delay_s
    bars = await delivery_repo.minute_bars(s, c.symbol, info.triggered_at, end + timedelta(minutes=2), delay)
    nifty = await delivery_repo.minute_bars(s, NIFTY, info.triggered_at, end + timedelta(minutes=2), delay)
    j = await s.get(Journal, c.id)
    fill = Fill(j.taken, j.entry_fill, j.r_multiple) if j is not None else None
    return info, measure(info, bars, nifty, fill)


async def draft_one(sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, llm: LlmClient | None,
                    c: TradeCard) -> str:  # fmt: skip
    rc = cfg.learning.reviews
    async with sessions() as s:
        info, m = await review_inputs(s, cfg, c)
    kind = kind_of(info.theoretical_r)
    guess = suggest(info, m, rc)
    fx = facts(info, m, ZoneInfo(cfg.timezone))
    cause = reason = None
    status = "skipped" if kind == "win" else "off"
    if kind == "loss" and llm is not None:
        try:
            res, cause, reason, ok = await asyncio.wait_for(draft_card_review(llm, fx, guess), rc.timeout_s)
            status = ("ok" if ok else "unchecked") if res.ok else res.status
        except TimeoutError:
            status = "failed"
        except Exception:
            log.exception("card review draft failed", extra={"card_id": c.id})
            status = "failed"
    async with sessions.begin() as s:
        await repo.add_review(
            s, card_id=c.id, kind=kind, outcome=c.status, theoretical_r=info.theoretical_r, facts=fx,
            suggested=guess, llm_cause=cause, llm_reason=reason, llm_status=status[:12],
        )  # fmt: skip
    log.info("card review drafted", extra={"card_id": c.id, "kind": kind, "suggested": guess, "llm": status})
    return kind


async def draft_reviews(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, llm: LlmClient | None
) -> int:
    async with sessions() as s:
        cards = await repo.unreviewed_cards(s, cfg.learning.reviews.batch)
    for c in cards:
        await draft_one(sessions, cfg, llm, c)
    return len(cards)


async def run_reviews(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, llm: LlmClient | None, stop: asyncio.Event
) -> None:
    """Background loop in the pipeline-worker: reviews are not time-critical, so they never block delivery."""
    rc = cfg.learning.reviews
    if not rc.enabled:
        return
    while not stop.is_set():
        try:
            await draft_reviews(sessions, cfg, llm)
        except Exception:
            log.exception("card reviews pass failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=rc.poll_s)


__all__ = ["draft_one", "draft_reviews", "review_inputs", "run_reviews"]
