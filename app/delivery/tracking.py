"""Card lifecycle service (HLD §7.3) and veto counterfactuals (HLD §10.2).

``track_cards`` replays each open card of the day over its closed 1-minute candles (point in time at ``t``)
and stores what changed: one ``card_event`` per status, the card's current status, and its theoretical R
once final. ``price_candidates`` does the same for every candidate that had a battle plan but was not
issued (vetoed / not selected), once the day's trading is over, so the metrics can say what each veto cost
or saved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import TradeCard
from app.db.repos import delivery as repo
from app.delivery.tracker import Levels, Track, track


@dataclass(frozen=True)
class Change:
    card_id: int
    symbol: str
    status: str
    ts: datetime
    price: float | None


def card_levels(c: TradeCard) -> Levels:
    return Levels(c.direction, c.entry_low, c.entry_high, c.sl, c.tp1, c.tp2, c.valid_until, c.force_exit_at)


def plan_levels(direction: int, plan: dict) -> Levels:
    return Levels(
        direction,
        float(plan["entry_low"]),
        float(plan["entry_high"]),
        float(plan["sl"]),
        float(plan["tp1"]),
        float(plan["tp2"]),
        datetime.fromisoformat(plan["valid_until"]),
        datetime.fromisoformat(plan["force_exit_at"]),
    )


def _card_values(tr: Track) -> dict:
    v: dict = {"status": tr.status}
    if tr.events:
        v["status_at"] = tr.events[-1][0]
    if tr.triggered_at is not None:
        v["triggered_at"] = tr.triggered_at
    if tr.final:
        v |= {"closed_at": tr.closed_at, "exit_price": tr.exit_price, "theoretical_r": tr.r_multiple}
    return v


async def track_cards(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, day, t: datetime
) -> list[Change]:
    """Advance every open card of ``day`` to ``t``; returns the new status changes, oldest first."""
    delay = cfg.market_data.candle_available_delay_s
    changes: list[Change] = []
    async with sessions.begin() as s:
        for c in await repo.open_cards(s, day):
            bars = await repo.minute_bars(s, c.symbol, c.approved_at, t, delay)
            tr = track(card_levels(c), bars, t, cfg.delivery.tp1_fraction)
            if not tr.events:
                continue
            new = set(await repo.add_events(s, c.id, tr.events))
            if not new:
                continue
            await repo.update_card(s, c.id, **_card_values(tr))
            changes += [Change(c.id, c.symbol, st, ts, px) for ts, st, px in tr.events if st in new]
    return sorted(changes, key=lambda x: x.ts)


async def price_candidates(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, day, t: datetime
) -> int:
    """Theoretical outcome of each candidate with a plan whose trading window is over by ``t``."""
    delay = cfg.market_data.candle_available_delay_s
    n = 0
    async with sessions.begin() as s:
        cache: dict[str, list] = {}
        for cand in await repo.untracked_candidates(s, day):
            lv = plan_levels(cand.direction, cand.plan or {})
            if t < lv.force_exit_at:
                continue  # still tradable: priced after the forced exit
            if cand.symbol not in cache:
                cache[cand.symbol] = await repo.minute_bars(s, cand.symbol, cand.ts, t, delay)
            bars = [b for b in cache[cand.symbol] if b.ts >= cand.ts]
            if not bars:
                await repo.set_candidate_outcome(s, cand.id, "no_data", None, t)
                n += 1
                continue
            tr = track(lv, bars, t, cfg.delivery.tp1_fraction)
            if not tr.final:
                continue
            await repo.set_candidate_outcome(s, cand.id, tr.status, tr.r_multiple, t)
            n += 1
    return n


__all__ = ["Change", "card_levels", "plan_levels", "price_candidates", "track_cards"]
