"""Daily Market Bias rules (Spec v2 §7.6), pure.

Each input scores +1 (at or beyond its bullish threshold), -1 (at or beyond its bearish threshold) or 0;
B is the weighted sum. Bullish if B >= 0.3, Bearish if B <= -0.3, else Neutral. Risk-off overrides all of
them when India VIX rises more than 10%, S&P futures fall more than 1.5%, or a major geopolitical event is
flagged. A missing or stale input scores 0 and is listed.

The LLM grades the same story "elevated" on one run and "major" on the next, so the geo flag has
hysteresis (``geo_flag``): it changes only when ``geo_confirm_runs`` runs in a row agree.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from app.core.config import BiasInputConfig, GlobalAnalystConfig

LABELS = ("bullish", "neutral", "bearish", "risk_off")
GEO_REASON = "major geopolitical event flagged"  # a risk-off reason on rows stored before 2026-12-19


def geo_in_force(geo: dict | None, risk_off_reasons: list[str] | None) -> bool:
    """Whether a stored bias run had the geo flag on. The flag is a warning: it never sets risk-off (a year
    of India VIX spikes showed stress days were no worse for setups, and the flag fired in calm markets).
    Rows stored before it carried ``confirmed`` only as a risk-off reason."""
    g = geo or {}
    return bool(g.get("confirmed", GEO_REASON in (risk_off_reasons or [])))


@dataclass(frozen=True)
class Observation:
    value: float  # the measure the rule reads: % change, % premium, or Rs crore
    at: datetime  # observation time
    source: str
    detail: dict = field(default_factory=dict)


def input_score(cfg: BiasInputConfig, value: float) -> int:
    """Thresholds may point either way (VIX: bullish is a fall)."""
    if cfg.bullish >= cfg.bearish:
        return 1 if value >= cfg.bullish else (-1 if value <= cfg.bearish else 0)
    return 1 if value <= cfg.bullish else (-1 if value >= cfg.bearish else 0)


@dataclass
class BiasResult:
    score: float
    label: str
    risk_off: bool
    risk_off_reasons: list[str]
    inputs: dict[str, dict]
    missing: list[str]


def geo_flag(major: bool | None, history: Sequence[tuple[bool, bool]], runs: int) -> bool:
    """The geo-risk flag in force after this run.

    ``major``: this run's LLM grade is major (None: no LLM answer, the flag stays as it was). ``history``:
    earlier runs with an LLM answer, newest first, as (graded major, flag in force). The flag takes a
    grade once the last ``runs`` grades agree, else keeps its state."""
    before = history[0][1] if history else False
    if major is None:
        return before
    grades = [major, *(h[0] for h in history[: runs - 1])]
    return major if len(grades) == runs and len(set(grades)) == 1 else before


def compute_bias(
    cfg: GlobalAnalystConfig,
    obs: dict[str, Observation | None],
    now: datetime,
    *,
    spx_change: float | None = None,
) -> BiasResult:
    inputs: dict[str, dict] = {}
    missing: list[str] = []
    b = 0.0
    for name, ic in cfg.inputs.items():
        o = obs.get(name)
        stale = o is not None and (now - o.at).total_seconds() > ic.max_age_h * 3600
        if o is None or stale:
            missing.append(name)
            seen = {"value": round(o.value, 4), "at": o.at.isoformat()} if o else {}
            why = "stale" if stale else "no data"
            inputs[name] = {"score": 0, "weight": ic.weight, "missing": why, **seen}
            continue
        sc = input_score(ic, o.value)
        b += ic.weight * sc
        inputs[name] = {"score": sc, "weight": ic.weight, "value": round(o.value, 4), "at": o.at.isoformat(),
                        "source": o.source, **o.detail}  # fmt: skip
    b = round(b, 4)
    reasons: list[str] = []
    vix = obs.get("india_vix")
    if vix is not None and "india_vix" not in missing and vix.value > cfg.risk_off_vix_pct:
        reasons.append(f"India VIX up {vix.value:.1f}%")
    if spx_change is not None and spx_change < cfg.risk_off_spx_pct:
        reasons.append(f"S&P 500 futures down {abs(spx_change):.1f}%")
    if reasons:
        label = "risk_off"
    elif b >= cfg.bullish_at:
        label = "bullish"
    elif b <= cfg.bearish_at:
        label = "bearish"
    else:
        label = "neutral"
    return BiasResult(b, label, bool(reasons), reasons, inputs, missing)
