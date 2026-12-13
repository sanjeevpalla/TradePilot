"""Baselines, alternative scorers and veto value (HLD §10.2), pure, over stored candidates.

Every pipeline run stores each ticker it saw, with battle plans in both directions ("shadow") priced after
the 15:15 exit. A rule picks, run by run in time order, the best eligible candidate per side until the
day's limit (``cards_per_side``), a stock at most once a day, and takes its shadow outcome in the chosen
direction. Vetoes are not applied to these picks, so they are compared with the champion rule without
vetoes ("A, no vetoes") as well as with the real cards.

Limitation: candidates exist only for stocks with news sentiment, so "technical only" ranks the news
universe by T; a whole-universe technical backtest (Spec v2 §14.1, technical side) is separate.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from app.core.config import CostsConfig, StrategyConfig
from app.metrics.costs import NO_TRADE, Trade, default_qty, estimated_hits, exit_count, net_r
from app.metrics.stats import Outcome


@dataclass(frozen=True)
class Cand:
    ts: datetime
    day: date
    symbol: str
    s: float
    t: float | None
    score: float | None
    grade: str | None
    reaction: str | None
    regime: str | None
    rvol: float | None
    plans: dict[int, dict] = field(default_factory=dict)
    outcomes: dict[int, tuple[str, float | None, int]] = field(default_factory=dict)  # (status, R, exits)


Rule = Callable[[Cand], tuple[int, float] | None]  # -> (direction, rank: higher is better) or None


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def rules(sc: StrategyConfig) -> dict[str, Rule]:
    def champion(c: Cand):
        if c.t is None or c.score is None or c.grade == "C" or abs(c.s) < sc.s_min:
            return None
        d = _sign(c.s)
        return (d, abs(c.score)) if d * c.t >= sc.t_min else None

    def sentiment(c: Cand):
        if c.grade == "C" or abs(c.s) < sc.s_min:
            return None
        return _sign(c.s), abs(c.s)

    def technical(c: Cand):
        if c.t is None or abs(c.t) < sc.t_min:
            return None
        return _sign(c.t), abs(c.t)

    def reaction_gated(c: Cand):
        return champion(c) if c.reaction in ("confirming", "unreacted") else None

    def fade(c: Cand):
        if c.reaction != "contradicting" or (c.rvol or 0) < sc.plan.breakout_rvol or abs(c.s) < sc.s_min:
            return None
        return -_sign(c.s), abs(c.s)

    return {
        "A, no vetoes": champion,
        "B: reaction-gated": reaction_gated,
        "D: fade (report only)": fade,
        "Sentiment only": sentiment,
        "Technical only": technical,
    }


@dataclass(frozen=True)
class Pick:
    cand: Cand
    direction: int


def select(cands: Sequence[Cand], rule: Rule, per_side: int) -> list[Pick]:
    picks: list[Pick] = []
    by_day: dict[date, list[Cand]] = {}
    for c in cands:
        by_day.setdefault(c.day, []).append(c)
    for _, day in sorted(by_day.items()):
        runs: dict[datetime, list[Cand]] = {}
        for c in day:
            runs.setdefault(c.ts, []).append(c)
        count = {1: 0, -1: 0}
        used: set[str] = set()
        for _, run in sorted(runs.items()):
            scored = [(c, rule(c)) for c in run if c.symbol not in used and c.plans]
            for side in (1, -1):
                if count[side] >= per_side:
                    continue
                ok = [
                    (c, r[1])
                    for c, r in scored
                    if r and r[0] == side and side in c.plans and c.symbol not in used
                ]
                if not ok:
                    continue
                best = max(ok, key=lambda x: x[1])[0]
                picks.append(Pick(best, side))
                used.add(best.symbol)
                count[side] += 1
    return picks


def random_picks(cands: Sequence[Cand], times: Sequence[datetime], seed: int) -> list[Pick]:
    """At each time the real system issued a card: a random stock from that run, random direction."""
    runs: dict[datetime, list[Cand]] = {}
    for c in cands:
        if c.plans:
            runs.setdefault(c.ts, []).append(c)
    out = []
    for i, t in enumerate(sorted(times)):
        pool = sorted(runs.get(t, []), key=lambda c: c.symbol)
        if not pool:
            continue
        rng = random.Random(seed * 100_003 + t.toordinal() * 31 + i)
        c = rng.choice(pool)
        d = rng.choice([d for d in (1, -1) if d in c.plans])
        out.append(Pick(c, d))
    return out


def outcome_of(p: Pick, costs: CostsConfig, sc: StrategyConfig, key: str = "") -> Outcome | None:
    """The pick's result after costs, or None when it was never entered (expired / no data / unpriced)."""
    o = p.cand.outcomes.get(p.direction)
    plan = p.cand.plans.get(p.direction)
    if o is None or plan is None or o[0] in NO_TRADE or o[1] is None:
        return None
    entry = float(plan["entry_high"] if p.direction > 0 else plan["entry_low"])
    r = float(plan["r"])
    qty = default_qty(sc.capital, sc.risk_pct["Medium"], r)
    net = net_r(costs, Trade(p.direction, entry, r, qty, float(o[1]), o[0], o[2] if len(o) > 2 else 1))
    return Outcome(p.cand.day, p.cand.symbol, p.direction, net, o[0], key, float(o[1]))


@dataclass
class VetoValue:
    n: int
    name: str
    rejections: int = 0  # distinct (day, stock, side) setups it rejected
    entered: int = 0  # of those, how many would have been entered
    total_r: float = 0.0  # theoretical R after costs of what it rejected
    avg_r: float | None = None
    review: bool = False  # blocking winners: avg above the threshold over enough rejections


@dataclass(frozen=True)
class Rejected:
    day: date
    symbol: str
    direction: int
    veto_n: int
    veto_name: str
    outcome: str | None
    gross_r: float | None
    plan: dict | None


def veto_value(rows: Sequence[Rejected], costs: CostsConfig, sc: StrategyConfig, review_min: int,
               review_avg: float) -> list[VetoValue]:  # fmt: skip
    seen: set[tuple] = set()
    out: dict[int, VetoValue] = {}
    for x in rows:
        k = (x.day, x.symbol, x.direction, x.veto_n)
        if k in seen:
            continue  # the same setup rejected again by later runs counts once
        seen.add(k)
        v = out.setdefault(x.veto_n, VetoValue(x.veto_n, x.veto_name))
        v.rejections += 1
        if x.plan is None or x.outcome is None or x.outcome in NO_TRADE or x.gross_r is None:
            continue
        entry = float(x.plan["entry_high"] if x.direction > 0 else x.plan["entry_low"])
        r = float(x.plan["r"])
        hits = estimated_hits(x.outcome, len(x.plan.get("targets") or [0, 0]))
        net = net_r(costs, Trade(x.direction, entry, r, default_qty(sc.capital, sc.risk_pct["Medium"], r),
                                 x.gross_r, x.outcome, exit_count(x.outcome, hits)))  # fmt: skip
        v.entered += 1
        v.total_r = round(v.total_r + net, 4)
    for v in out.values():
        v.avg_r = round(v.total_r / v.entered, 4) if v.entered else None
        v.review = v.rejections >= review_min and (v.avg_r or 0) > review_avg
    return sorted(out.values(), key=lambda v: v.n)


__all__ = [
    "Cand",
    "Pick",
    "Rejected",
    "VetoValue",
    "outcome_of",
    "random_picks",
    "rules",
    "select",
    "veto_value",
]
