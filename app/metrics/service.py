"""Metrics read side (HLD §9.1 ``/metrics/*``, §10.2) and the kill switch, over live or replay results.

Results are in R after costs (Spec v2 §14.1). A card counts as a trade once its entry came (anything but
expired); open cards are not counted yet. Paper results use every card, taken or skipped, by its
theoretical outcome; the trader's actual fills are reported beside them from the journal.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.models import Candidate, TradeCard
from app.db.repos import delivery as delivery_repo
from app.db.repos import metrics as repo
from app.metrics import entry as entry_cmp
from app.metrics.baselines import Cand, Rejected, outcome_of, random_picks, rules, select, veto_value
from app.metrics.costs import NO_TRADE, Trade, exit_count, net_r
from app.metrics.killswitch import Closed, rolling, should_pause
from app.metrics.stats import Outcome, breakdown, by_month, gates, perf

log = logging.getLogger("app.metrics")

GROUPS = ("regime", "evidence_grade", "reaction_state", "conviction", "setup", "bias_label", "point_in_time")
PIT_CLEAN = "clean"


def pit_key(flags: list[str]) -> str:
    return " + ".join(flags) if flags else PIT_CLEAN


def card_net_r(cfg: AppConfig, c: TradeCard) -> float | None:
    if c.theoretical_r is None or c.status in NO_TRADE:
        return None
    entry = c.entry_high if c.direction > 0 else c.entry_low
    return net_r(
        cfg.metrics.costs,
        Trade(c.direction, entry, c.r, c.qty, c.theoretical_r, c.status, exit_count(c.status, c.targets_hit)),
    )


def card_outcomes(
    cfg: AppConfig, cards: list[TradeCard], key: str | Callable[[TradeCard], str] | None = None
) -> list[Outcome]:
    out = []
    for c in cards:
        r = card_net_r(cfg, c)
        if r is None:
            continue
        k = key(c) if callable(key) else "" if key is None else str(getattr(c, key) or "n/a")
        out.append(Outcome(c.trading_day, c.symbol, c.direction, r, c.status, k, c.theoretical_r))
    return out


def to_cand(c: Candidate) -> Cand:
    sh = c.shadow or {}
    plans = {int(k): v for k, v in (sh.get("plans") or {}).items() if v}
    outs = {
        int(k): (v[0], v[1], int(v[2]) if len(v) > 2 else 1)
        for k, v in (sh.get("outcomes") or {}).items()
        if v
    }
    return Cand(c.ts, c.trading_day, c.symbol, c.s, c.t, c.score, c.evidence_grade,
                (c.reaction or {}).get("state"), c.regime, sh.get("rvol"), plans, outs)  # fmt: skip


def _rejected(c: Candidate) -> Rejected | None:
    if c.status != "vetoed":
        return None
    v = next((v for v in reversed(c.veto_results or []) if v.get("action") == "reject"), None)
    if v is not None:
        n, name = int(v["n"]), str(v["name"])
    elif c.reason.startswith("kill switch"):
        n, name = 98, "kill_switch"
    elif c.reason.startswith("system pause"):
        n, name = 97, "system_pause"
    else:
        n, name = 99, "sizing / conviction"  # rejected after the chain (veto 4 High-only, quantity 0)
    plan = c.plan if isinstance(c.plan, dict) else None
    return Rejected(
        c.trading_day, c.symbol, c.direction, n, name, c.theoretical_outcome, c.theoretical_r, plan
    )


async def performance(s: AsyncSession, cfg: AppConfig, start: date, end: date, replay_id: int | None) -> dict:
    cards = await repo.cards_range(s, start, end, replay_id)
    outs = card_outcomes(cfg, cards)
    months = by_month(outs)
    p = perf(outs)
    # Point in time (HLD §10.2): the gates use only trades whose news needs no assumption
    flags = await repo.pit_flags(s, cards)
    clean_cards = [c for c in cards if not flags.get(c.id)]
    clean = card_outcomes(cfg, clean_cards)
    entered = [flags.get(c.id, []) for c in cards if card_net_r(cfg, c) is not None]
    pit = {
        "trades": len(entered),
        "flagged": sum(1 for f in entered if f),
        "pre_cutoff": sum(1 for f in entered if "pre_cutoff" in f),
        "backfill_assumed": sum(1 for f in entered if "backfill_assumed" in f),
        "without": perf(clean).as_dict(),
    }
    tech = None
    if outs:
        cands = [to_cand(c) for c in await repo.priced_candidates(s, start, end, replay_id)]
        tech = perf(_baseline(cfg, cands, "Technical only"))
    actual: dict[str, Any] | None = None if replay_id is not None else {}
    if actual is not None and cards:
        jr = await delivery_repo.journal_for(s, [c.id for c in cards])
        taken = [j for j in jr.values() if j.taken]
        rs = [j.r_multiple for j in taken if j.r_multiple is not None]
        actual = {
            "taken": len(taken),
            "skipped": sum(1 for j in jr.values() if j.taken is False),
            "closed": len(rs),
            "avg_r": round(sum(rs) / len(rs), 4) if rs else None,
            "pnl": round(sum(j.pnl or 0 for j in taken), 2),
        }
    return {
        "cards": len(cards),
        "entered": len(outs),
        "expired": sum(1 for c in cards if c.status == "expired"),
        "missed": sum(1 for c in cards if c.status == "missed"),
        "cancelled": sum(1 for c in cards if c.status == "cancelled"),
        "open": sum(1 for c in cards if c.closed_at is None),
        "performance": p.as_dict(),
        "months": {m: v.as_dict(curve=False) for m, v in months.items()},
        "gates": [g.__dict__ for g in gates(cfg.metrics.gates, perf(clean), by_month(clean), tech)],
        "point_in_time": pit,
        "actual": actual,
    }


def _baseline(cfg: AppConfig, cands: list[Cand], name: str) -> list[Outcome]:
    rule = rules(cfg.strategy)[name]
    picks = select(cands, rule, cfg.strategy.cards_per_side)
    return [
        o for o in (outcome_of(p, cfg.metrics.costs, cfg.strategy, p.cand.regime or "") for p in picks) if o
    ]


async def baselines(s: AsyncSession, cfg: AppConfig, start: date, end: date, replay_id: int | None) -> dict:
    cards = await repo.cards_range(s, start, end, replay_id)
    cands = [to_cand(c) for c in await repo.priced_candidates(s, start, end, replay_id)]
    out: dict[str, dict] = {"System (cards)": perf(card_outcomes(cfg, cards, "regime")).as_dict()}
    regimes: dict[str, dict] = {"System (cards)": _cells(cfg, card_outcomes(cfg, cards, "regime"))}
    for name in rules(cfg.strategy):
        o = _baseline(cfg, cands, name)
        out[name] = perf(o).as_dict()
        regimes[name] = _cells(cfg, o)
    times = [c.approved_at for c in cards]
    rnd = [o for o in (outcome_of(p, cfg.metrics.costs, cfg.strategy, p.cand.regime or "")
                       for p in random_picks(cands, times, cfg.metrics.random_seed)) if o]  # fmt: skip
    out["Random"] = perf(rnd).as_dict()
    regimes["Random"] = _cells(cfg, rnd)
    return {"candidates_priced": len(cands), "scorers": out, "by_regime": regimes}


def _cells(cfg: AppConfig, outs: list[Outcome]) -> dict[str, dict]:
    return {k: v.as_dict(curve=False) | {"enough": v.trades >= cfg.metrics.min_cell_trades}
            for k, v in breakdown(outs).items()}  # fmt: skip


async def breakdowns(s: AsyncSession, cfg: AppConfig, start: date, end: date, replay_id: int | None) -> dict:
    cards = await repo.cards_range(s, start, end, replay_id)
    flags = await repo.pit_flags(s, cards)
    keys: dict[str, str | Callable[[TradeCard], str]] = {g: g for g in GROUPS}
    keys["point_in_time"] = lambda c: pit_key(flags.get(c.id, []))
    return {g: _cells(cfg, card_outcomes(cfg, cards, keys[g])) for g in GROUPS}


async def vetoes(
    s: AsyncSession, cfg: AppConfig, start: date, end: date, replay_id: int | None
) -> list[dict]:
    rows = [r for r in (_rejected(c) for c in await repo.priced_candidates(s, start, end, replay_id)) if r]
    m = cfg.metrics
    return [
        v.__dict__ for v in veto_value(rows, m.costs, cfg.strategy, m.veto_review_min, m.veto_review_avg_r)
    ]


async def entry_modes(s: AsyncSession, cfg: AppConfig, start: date, end: date, replay_id: int | None) -> dict:
    """The same plans under each entry variant (strategy.entry.shadow): cards, and every distinct setup."""
    rows = [
        p for p in (entry_cmp.read(c) for c in await repo.priced_candidates(s, start, end, replay_id)) if p
    ]
    ec = cfg.strategy.entry
    names = list(dict.fromkeys([ec.live_variant, *ec.shadow]))
    args = (names, ec.live_variant, cfg.metrics.costs, cfg.strategy)
    return {
        "live": ec.live_variant,
        "cards": entry_cmp.compare([p for p in rows if p.card], *args),
        "setups": entry_cmp.compare(entry_cmp.setups(rows), *args),
    }


# -- kill switch ------------------------------------------------------------------------------------------


async def pause_reason(s: AsyncSession) -> str | None:
    st = await repo.strategy_state(s)
    return st.reason if st is not None and st.paused else None


async def evaluate_kill_switch(s: AsyncSession, cfg: AppConfig, now: datetime) -> str | None:
    """Pause when a trigger fires and cards are not paused yet; returns the reason of a new pause.

    Only cards closed after the last resume count, so a resume is not undone by the same history."""
    st = await repo.strategy_state(s)
    if st is not None and st.paused:
        return None
    since = st.ts if st is not None else None
    closed = []
    for c in await repo.closed_live_cards(s):
        r = card_net_r(cfg, c)
        if r is None or (since is not None and c.closed_at is not None and c.closed_at <= since):
            continue
        closed.append(Closed(r, c.status))
    reason, rolling = should_pause(closed, cfg.metrics.kill_switch)
    if reason is None:
        return None
    await repo.add_state(s, ts=now, paused=True, reason=reason, rolling=rolling)
    log.warning("kill switch: cards paused", extra={"reason": reason, "alert": True, "notify": False})
    return reason


async def state(s: AsyncSession, cfg: AppConfig) -> dict:
    st = await repo.strategy_state(s)
    since = st.ts if st is not None and not st.paused else None
    closed = [
        Closed(r, c.status)
        for c in await repo.closed_live_cards(s)
        if (r := card_net_r(cfg, c)) is not None and (since is None or (c.closed_at and c.closed_at > since))
    ]
    return {
        "paused": bool(st and st.paused),
        "reason": st.reason if st and st.paused else None,
        "since": st.ts if st else None,
        "note": st.note if st else None,
        "rolling": rolling(closed, cfg.metrics.kill_switch.window),
        "enabled": cfg.metrics.kill_switch.enabled,
    }


async def resume(s: AsyncSession, cfg: AppConfig, note: str, now: datetime) -> dict:
    await repo.add_state(s, ts=now, paused=False, reason=None, note=note, rolling=None)
    return await state(s, cfg)
