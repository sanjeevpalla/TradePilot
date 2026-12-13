"""Walk-forward re-fit of the score weights and minimums (HLD §10.3), pure.

Learns from **all priced candidates**, not only cards: each candidate carries its plan both ways and the
theoretical outcome of each, so any weights and minimums can be re-scored without re-running the pipeline.
The selection is the baselines' (best per side per run, one card per side per day, no vetoes), so it
measures the ranking, not the whole system; the paired replay of the challenger then tests the full system.

Walk-forward: for each month after the first ``fit_months``, choose the best parameter set on the months
before it and score it on that month. Out-of-sample results of the re-fit are compared with the champion's
parameters on the same months. The proposal is fitted on the ``fit_months`` before the latest month, so the
latest month stays out of sample for its paired replay.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from app.core.config import CostsConfig, RefitConfig, StrategyConfig
from app.metrics.baselines import Cand, outcome_of, select
from app.metrics.stats import Outcome, perf


@dataclass(frozen=True)
class Params:
    s_weight: float
    s_min: float
    t_min: float

    def overrides(self) -> dict[str, float]:
        return {
            "strategy.s_weight": self.s_weight,
            "strategy.s_min": self.s_min,
            "strategy.t_min": self.t_min,
        }


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def rule(p: Params):
    def score(c: Cand):
        if c.t is None or c.grade == "C" or abs(c.s) < p.s_min:
            return None
        d = _sign(c.s)
        if d * c.t < p.t_min:
            return None
        sc = p.s_weight * c.s + (1 - p.s_weight) * c.t
        return (d, abs(sc)) if _sign(sc) == d else None

    return score


def outcomes(cands: Sequence[Cand], p: Params, costs: CostsConfig, sc: StrategyConfig) -> list[Outcome]:
    picks = select(cands, rule(p), sc.cards_per_side)
    return [o for o in (outcome_of(x, costs, sc) for x in picks) if o]


def grid(rc: RefitConfig) -> list[Params]:
    return [Params(w, s, t) for w, s, t in itertools.product(rc.s_weight, rc.s_min, rc.t_min)]


def best(cands: Sequence[Cand], params: Sequence[Params], rc: RefitConfig, costs: CostsConfig,
         sc: StrategyConfig) -> tuple[Params | None, dict]:  # fmt: skip
    """Highest expectancy with enough trades; ties go to the set closest to the champion's, so a proposal
    changes nothing that does not matter."""
    top: tuple[float, float, Params] | None = None
    stats: dict = {}
    for p in params:
        pf = perf(outcomes(cands, p, costs, sc))
        if pf.trades < rc.min_fit_trades or pf.expectancy is None:
            continue
        key = (
            pf.expectancy,
            -(abs(p.s_weight - sc.s_weight) + abs(p.s_min - sc.s_min) + abs(p.t_min - sc.t_min)),
        )
        if top is None or key > top[:2]:
            top = (*key, p)
            stats = {"trades": pf.trades, "expectancy": pf.expectancy}
    return (top[2] if top else None), stats


def _month(d: date) -> str:
    return f"{d:%Y-%m}"


def walk_forward(cands: Sequence[Cand], rc: RefitConfig, costs: CostsConfig, sc: StrategyConfig,
                 min_delta_r: float) -> dict:  # fmt: skip
    months = sorted({_month(c.day) for c in cands})
    champ = Params(sc.s_weight, sc.s_min, sc.t_min)
    report: dict = {"months": months, "champion": champ.overrides(), "folds": [], "proposal": None}
    if len(months) < rc.fit_months + 1:
        report["reason"] = f"needs {rc.fit_months + 1} months of priced candidates, has {len(months)}"
        return report
    by_month: dict[str, list[Cand]] = {}
    for c in cands:
        by_month.setdefault(_month(c.day), []).append(c)
    params = grid(rc)
    oos_fit: list[Outcome] = []
    oos_champ: list[Outcome] = []
    for i in range(rc.fit_months, len(months)):
        fit = [c for m in months[i - rc.fit_months : i] for c in by_month[m]]
        test = by_month[months[i]]
        p, fit_stats = best(fit, params, rc, costs, sc)
        champ_out = outcomes(test, champ, costs, sc)
        fit_out = outcomes(test, p, costs, sc) if p else []
        oos_fit += fit_out
        oos_champ += champ_out
        report["folds"].append({
            "test_month": months[i], "params": p.overrides() if p else None, "fit": fit_stats,
            "test": perf(fit_out).as_dict(curve=False), "champion_test": perf(champ_out).as_dict(curve=False),
        })  # fmt: skip
    rf, ch = perf(oos_fit), perf(oos_champ)
    report["out_of_sample"] = {"refit": rf.as_dict(curve=False), "champion": ch.as_dict(curve=False)}
    delta = (
        None if rf.expectancy is None or ch.expectancy is None else round(rf.expectancy - ch.expectancy, 4)
    )
    report["delta_r"] = delta
    last = [c for m in months[-rc.fit_months - 1 : -1] for c in by_month[m]]
    final, final_stats = best(last, params, rc, costs, sc)
    report["final_fit"] = {"months": months[-rc.fit_months - 1 : -1], **final_stats}
    if rf.trades < rc.min_test_trades:
        report["reason"] = f"{rf.trades} out-of-sample trades, needs {rc.min_test_trades}"
    elif delta is None or delta < min_delta_r:
        report["reason"] = f"out-of-sample gain {delta}R is below {min_delta_r}R"
    elif final is None or final == champ:
        report["reason"] = "the latest fit keeps the champion's parameters"
    else:
        report["proposal"] = final.overrides()
        report["test_month"] = months[-1]
        report["reason"] = f"out-of-sample gain {delta:+.2f}R over {rf.trades} trades"
    return report


__all__ = ["Params", "best", "grid", "outcomes", "rule", "walk_forward"]
