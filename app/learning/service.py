"""Card reviews (HLD §10.3): build the facts of each closed card, guess the cause, ask the LLM for a draft."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import AppConfig, LoadedConfig
from app.db.models import Candidate, Journal, TradeCard
from app.db.repos import delivery as delivery_repo
from app.db.repos import learning as repo
from app.db.repos import metrics as metrics_repo
from app.evaluation import service as ev_service
from app.ingest.calendar import TradingCalendar
from app.learning.challenger import effective, propose, settle
from app.learning.refit import walk_forward
from app.learning.reviews import CardInfo, Fill, facts, kind_of, measure, suggest
from app.llm.client import LlmClient
from app.llm.tasks import draft_card_review
from app.metrics.service import to_cand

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


REFIT_KEY = "learning:refit:last"
REFIT_EVERY = timedelta(days=90)  # quarterly (HLD §10.3)


async def run_refit(sessions: async_sessionmaker[AsyncSession], loaded: LoadedConfig, now: datetime,
                    *, force: bool = False) -> dict:  # fmt: skip
    """Walk-forward re-fit on every priced live candidate; queues a challenger when it finds a better set."""
    cfg = loaded.config
    rc, cc = cfg.learning.refit, cfg.learning.challenger
    async with sessions() as s:
        cards = len(await metrics_repo.closed_live_cards(s))
        report: dict = {"at": now.isoformat(), "closed_cards": cards, "proposal": None}
        if cards < rc.min_cards and not force:
            return report | {"reason": f"{cards} closed paper cards, the first re-fit needs {rc.min_cards}"}
        eff = await effective(s, cfg, loaded.version)
        rows = await metrics_repo.priced_candidates(s, date(2000, 1, 1), now.date(), None)
    cands = [to_cand(c) for c in rows]
    report |= {"candidates": len(cands)}
    report |= walk_forward(cands, rc, cfg.metrics.costs, eff.cfg.strategy, cc.min_delta_r)
    if report["proposal"]:
        test = report["test_month"]
        start = date.fromisoformat(f"{test}-01")
        end = max(c.day for c in cands)
        fit_months = report["final_fit"]["months"]
        trained = (date.fromisoformat(f"{fit_months[0]}-01"), start - timedelta(days=1))
        reason = f"Quarterly re-fit: {report['reason']}; fitted on {fit_months[0]} to {fit_months[-1]}"
        async with sessions.begin() as s:
            mv, run_id = await propose(s, loaded, report["proposal"], reason, "refit", start, end,
                                       trained=trained, report=report)  # fmt: skip
        report |= {"model_version_id": mv.id, "challenger_run_id": run_id}
    log.info("re-fit", extra={k: report.get(k) for k in ("closed_cards", "candidates", "reason", "delta_r")})
    return report


async def last_refit(redis: Redis | None) -> dict | None:
    if redis is None:
        return None
    with contextlib.suppress(Exception):
        raw = await redis.get(REFIT_KEY)
        return json.loads(raw) if raw else None
    return None


async def save_refit(redis: Redis | None, report: dict) -> None:
    if redis is not None:
        with contextlib.suppress(Exception):
            await redis.set(REFIT_KEY, json.dumps(report, default=str))


async def evaluation_pass(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, now: datetime, attempted: set[str]
) -> None:
    """Outside market hours: rebuild the calibration table when labels changed; study last month's alpha
    decay once it has ended."""
    async with sessions() as s:
        changed = await ev_service.labels_changed(s)
        studied = await ev_service.months_studied(s)
    if changed:
        async with sessions.begin() as s:
            n = await ev_service.rebuild_calibration(s, now)
        log.info("evidence calibration rebuilt", extra={"cells": n})
    local = now.astimezone(ZoneInfo(cfg.timezone))
    prev = (local.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if cfg.evaluation.alpha_decay.enabled and prev not in studied and prev not in attempted:
        attempted.add(prev)  # a month with no events stores no rows: try it once per worker start
        out = await ev_service.run_alpha_decay(sessions, cfg, prev, now)
        log.info("alpha-decay study", extra={k: out[k] for k in ("month", "events", "cells", "p75_delay_s")})


async def run_learning(
    sessions: async_sessionmaker[AsyncSession], loaded: LoadedConfig, llm: LlmClient | None,
    calendar: TradingCalendar, clock: Clock, redis: Redis | None, stop: asyncio.Event,
) -> None:  # fmt: skip
    """Background loop in the pipeline-worker: card reviews, judging finished challengers, the quarterly
    re-fit (outside market hours). None of it is time-critical, so it never blocks delivery."""
    cfg = loaded.config
    rc = cfg.learning.reviews
    tz = ZoneInfo(cfg.timezone)
    attempted: set[str] = set()
    while not stop.is_set():
        now = clock.now()
        try:
            if rc.enabled:
                await draft_reviews(sessions, cfg, llm)
            await settle(sessions, cfg, now)
            local = now.astimezone(tz)
            in_session = calendar.is_trading_day(local.date()) and (
                cfg.session.market_open <= local.time() <= cfg.session.market_close
            )
            if not in_session:
                await evaluation_pass(sessions, cfg, now, attempted)
            if cfg.learning.refit.enabled and not in_session:
                last = await last_refit(redis)
                due = last is None or now - datetime.fromisoformat(last["at"]) >= REFIT_EVERY
                if due and redis is not None:
                    await save_refit(redis, await run_refit(sessions, loaded, now))
        except Exception:
            log.exception("learning pass failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=rc.poll_s)


__all__ = [
    "draft_one",
    "draft_reviews",
    "last_refit",
    "review_inputs",
    "run_learning",
    "run_refit",
    "save_refit",
]
