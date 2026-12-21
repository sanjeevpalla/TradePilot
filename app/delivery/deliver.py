"""Card delivery (HLD §5.6): the LLM "Why", the dashboard stream and Telegram.

Runs after the pipeline run, outside its lock: a slow LLM never delays the next run. The "Why" gets
``explain_timeout_s``; on time-out, refusal, an error or a sentence with a number not in the card's facts
(grounding), the template sentence stays and the rejected draft is kept for review.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import time as _time
from datetime import datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import Candidate, TradeCard
from app.db.repos import delivery as repo
from app.delivery.telegram import Telegram, card_text, moved_text, record_only_text, status_text
from app.delivery.tracking import Change, current_trader_delay
from app.llm.client import LlmClient
from app.llm.tasks import explain_card

log = logging.getLogger("app.delivery")

CARD_EVENTS = "cards.events"  # dashboard live updates (WebSocket /ws/cards)
ALERT_TTL_S = 6 * 3600


async def publish(redis: Redis | None, **fields) -> None:
    if redis is None:
        return
    with contextlib.suppress(Exception):
        await redis.xadd(CARD_EVENTS, {k: "" if v is None else str(v) for k, v in fields.items()},
                         maxlen=10_000)  # fmt: skip


class Notifier:
    """Telegram with a once-only guard per key (Redis), so restarts and retries do not repeat a message."""

    def __init__(self, tg: Telegram | None, redis: Redis | None, enabled: bool = True):
        self.tg = tg if tg is not None and tg.enabled and enabled else None
        self.redis = redis

    @property
    def enabled(self) -> bool:
        return self.tg is not None

    async def once(self, key: str, text: str, ttl_s: int = ALERT_TTL_S) -> bool:
        if self.tg is None:
            return False
        if self.redis is not None:
            try:
                if not await self.redis.set(f"tg:{key}", "1", nx=True, ex=ttl_s):
                    return False
            except Exception:
                pass
        ok = await self.tg.send(text)
        if not ok and self.redis is not None:
            with contextlib.suppress(Exception):
                await self.redis.delete(f"tg:{key}")  # try again next time
        return ok


def card_facts(c: TradeCard, headline: str | None, tech: dict | None) -> dict:
    """Only what the "Why" may say: every number in it must be one of these."""
    tech = tech or {}
    price, vwap = tech.get("price"), tech.get("vwap")
    side = None if price is None or vwap is None else "above" if price > vwap else "below"
    return {
        "symbol": c.symbol,
        "direction": "long" if c.direction > 0 else "short",
        "headline": headline,
        "setup": c.setup,
        "S": f"{c.s:+.2f}",
        "T": f"{c.t:+.2f}",
        "score": f"{c.score:+.2f}",
        "evidence_grade": c.evidence_grade,
        "reaction": c.reaction_state,
        "late": "yes" if c.late else None,
        "rvol": f"{tech['rvol']:.1f}" if tech.get("rvol") is not None else None,
        "price_vs_vwap": side,
        "gap_pct": f"{tech['gap_pct']:+.1f}" if tech.get("gap_pct") is not None else None,
        "market_bias": c.bias_label,
        "regime": c.regime,
    }


async def explain(llm: LlmClient | None, facts: dict, timeout_s: float) -> tuple[str | None, str | None]:
    """(why, rejected draft); both None when the LLM is off, slow or failing."""
    if llm is None:
        return None, None
    try:
        res, why, draft = await asyncio.wait_for(explain_card(llm, facts), timeout_s)
    except TimeoutError:
        log.info("card why timed out")
        return None, None
    except Exception:
        log.exception("card why failed")
        return None, None
    if not res.ok:
        return None, None
    if draft:
        log.info("card why not grounded", extra={"draft": draft})
    return why, draft


async def deliver_new_cards(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    llm: LlmClient | None,
    notifier: Notifier,
    redis: Redis | None,
    day,
    now: datetime,
) -> list[int]:
    t0 = _time.monotonic()
    async with sessions() as s:
        cards = await repo.unsent_cards(s, day)
        wait = timedelta(seconds=(await current_trader_delay(s, cfg)).seconds) if cards else timedelta(0)
        extra = {}
        for c in cards:
            cand = await s.get(Candidate, c.candidate_id)
            head = await repo.headline(s, cand.cluster_id, cand.cluster_version) if cand else None
            extra[c.id] = (head, cand.technicals if cand else None)
    sent: list[int] = []
    for c in cards:
        head, tech = extra[c.id]
        why, draft = await explain(llm, card_facts(c, head, tech), cfg.delivery.explain_timeout_s)
        at = now + timedelta(seconds=round(_time.monotonic() - t0, 3))  # after explain_card (HLD §10.0)
        values: dict = {"sent_at": at, "tradable_from": at + wait}
        if why:
            values |= {"why": why, "why_source": "llm"}
            c.why, c.why_source = why, "llm"
        elif draft:
            values["why_draft"] = draft
        async with sessions.begin() as s:
            await repo.update_card(s, c.id, **values)
        await notifier.once(f"card:{c.id}", card_text(c), ttl_s=86_400)
        await publish(redis, type="new", card_id=c.id, symbol=c.symbol, status=c.status)
        sent.append(c.id)
    return sent


async def announce_changes(
    sessions: async_sessionmaker[AsyncSession], changes: list[Change], notifier: Notifier, redis: Redis | None
) -> None:
    if not changes:
        return
    async with sessions() as s:
        cards = {c.id: c for c in [await s.get(TradeCard, i) for i in {x.card_id for x in changes}] if c}
    for ch in changes:
        c = cards.get(ch.card_id)
        if c is None:
            continue
        if ch.status == "record_only":  # a waiting card fell past the day's limits: do not enter it
            await notifier.once(f"card:{c.id}:record_only", record_only_text(c, ch.note), ttl_s=86_400)
        elif c.record_only:
            pass  # tracked for the record only: the UI hears of it, Telegram does not
        elif ch.status == "moved":  # one message per new zone
            await notifier.once(
                f"card:{c.id}:moved:{c.entry_low}:{c.entry_high}", moved_text(c), ttl_s=86_400
            )
        else:
            text = status_text(c, ch.status, ch.price) + (f" ({html.escape(ch.note)})" if ch.note else "")
            await notifier.once(f"card:{c.id}:{ch.status}", text, ttl_s=86_400)
        await publish(redis, type="status", card_id=c.id, symbol=c.symbol, status=ch.status, price=ch.price,
                      ts=ch.ts.isoformat())  # fmt: skip


__all__ = [
    "CARD_EVENTS",
    "Notifier",
    "announce_changes",
    "card_facts",
    "deliver_new_cards",
    "explain",
    "publish",
]
