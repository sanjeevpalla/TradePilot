"""Card reviews (HLD §10.3), pure: the facts of a closed card and a rule-based first guess of the cause.

Every entered card that closed gets a review. A losing card is classified by root cause (taxonomy below);
the LLM drafts the cause from these facts and the trader confirms or corrects it. A winning card gets the
lighter review: was the win for the stated reason? The rule-based guess is stored beside the LLM draft,
so a review always has a starting point even with the LLM off.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from app.core.config import ReviewConfig

# cause -> (meaning, what it feeds)
LOSS_CAUSES: dict[str, tuple[str, str]] = {
    "sentiment_wrong": (
        "The news was read in the wrong direction or materiality",
        "Sentiment fine-tune, prompts",
    ),
    "priced_in": (
        "The move had already happened before the card",
        "Priced-in limit, reaction-state thresholds",
    ),
    "too_slow": (
        "The move happened between publication and the entry",
        "Alpha-decay study, allowed event types",
    ),
    "technical_failure": ("News was right; the setup or levels failed", "Weights, ATR multiplier"),
    "macro_shock": ("Market-wide move after the card was issued", "Macro veto review"),
    "execution": (
        "Late entry, slippage, or not following the plan",
        "Trader process; not used to change the model",
    ),
    "normal_variance": ("Correct decision, unlucky outcome; within expected losses", "Nothing changes"),
}
WIN_CAUSES: dict[str, tuple[str, str]] = {
    "as_stated": ("Won for the stated reason: the news and the chart played out", "Confirms the setup"),
    "market_drift": ("Won mostly because the whole market moved the same way", "Market-bias weight review"),
    "other_reason": ("Won, but not for the stated reason", "Prompt and evidence review"),
}
CAUSES = {"loss": LOSS_CAUSES, "win": WIN_CAUSES}


class Bar(Protocol):
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float


@dataclass(frozen=True)
class CardInfo:
    """What a review needs from a closed card and its candidate."""

    symbol: str
    direction: int
    setup: str
    entry_low: float
    entry_high: float
    sl: float
    r: float
    targets: Sequence[float]
    targets_hit: int
    status: str
    theoretical_r: float
    approved_at: datetime
    triggered_at: datetime
    closed_at: datetime
    s: float
    t: float
    score: float
    evidence_grade: str | None
    late: bool
    bias_label: str | None
    regime: str | None
    reaction: dict | None  # the candidate's reaction at the decision
    headline: str | None


@dataclass(frozen=True)
class Fill:
    taken: bool | None
    entry_fill: float | None
    r_multiple: float | None


def kind_of(theoretical_r: float) -> str:
    return "loss" if theoretical_r < 0 else "win"


def _minutes(a: datetime | None, b: datetime | None) -> float | None:
    return None if a is None or b is None else (b - a).total_seconds() / 60


def measure(c: CardInfo, bars: Sequence[Bar], nifty: Sequence[Bar], fill: Fill | None) -> dict:
    """Numbers behind the review: excursions in R, timing in minutes, Nifty in %, execution in R."""
    d, worst = c.direction, (c.entry_high if c.direction > 0 else c.entry_low)
    inside = [b for b in bars if c.triggered_at <= b.ts < c.closed_at] or list(bars[:1])
    fav = [d * ((b.h if d > 0 else b.l) - worst) / c.r for b in inside]
    adv = [d * ((b.l if d > 0 else b.h) - worst) / c.r for b in inside]
    nf = [b for b in nifty if c.triggered_at <= b.ts < c.closed_at]
    nifty_pct = (nf[-1].c / nf[0].o - 1) * 100 if nf and nf[0].o else None
    rx = c.reaction or {}
    published = rx.get("published_at")
    if isinstance(published, str):
        published = datetime.fromisoformat(published)
    m = {
        "mfe_r": max(fav) if fav else None,
        "mae_r": min(adv) if adv else None,
        "nifty_pct": nifty_pct,
        "nifty_with_pct": None if nifty_pct is None else d * nifty_pct,
        "news_to_card_min": _minutes(published, c.approved_at),
        "card_to_entry_min": _minutes(c.approved_at, c.triggered_at),
        "in_trade_min": _minutes(c.triggered_at, c.closed_at),
        "move_atr": rx.get("move_atr"),
        "abnormal_nifty_atr": rx.get("abnormal_nifty_atr"),
        "reaction_state": rx.get("state"),
        "published_at": published,
        "taken": None if fill is None else fill.taken,
        "slippage_r": None,
        "actual_r": None,
    }
    if fill is not None and fill.taken and fill.entry_fill is not None:
        m["slippage_r"] = d * (fill.entry_fill - worst) / c.r  # > 0: paid more than the plan (long)
        m["actual_r"] = fill.r_multiple
    return m


def suggest(c: CardInfo, m: dict, rc: ReviewConfig) -> str:
    """First guess of the cause, in the order the evidence is strongest."""
    if kind_of(c.theoretical_r) == "win":
        with_mkt = m["nifty_with_pct"]
        return "market_drift" if with_mkt is not None and with_mkt >= rc.macro_move_pct else "as_stated"
    slip, actual = m["slippage_r"], m["actual_r"]
    if m["taken"] and (
        (slip is not None and slip > rc.execution_gap_r)
        or (actual is not None and actual < c.theoretical_r - rc.execution_gap_r)
    ):
        return "execution"
    if m["nifty_with_pct"] is not None and m["nifty_with_pct"] <= -rc.macro_move_pct:
        return "macro_shock"
    if m["reaction_state"] == "priced_in" or c.late:
        return "priced_in"
    slow = (m["news_to_card_min"] or 0) + (m["card_to_entry_min"] or 0)
    if slow > rc.too_slow_min and abs(m["move_atr"] or 0) >= rc.too_slow_move_atr:
        return "too_slow"
    if m["mfe_r"] is not None and m["mfe_r"] < rc.never_worked_r:
        return "sentiment_wrong"
    if m["mfe_r"] is not None and m["mfe_r"] >= rc.worked_then_failed_r:
        return "technical_failure"
    return "normal_variance"


def _f(x: float | None, fmt: str) -> str | None:
    return None if x is None else format(x, fmt)


def facts(c: CardInfo, m: dict, tz: ZoneInfo) -> dict[str, str | None]:
    """The review's inputs as text: every number the LLM may use appears here exactly as written."""
    hhmm = lambda t: None if t is None else f"{t.astimezone(tz):%H:%M}"  # noqa: E731
    return {
        "symbol": c.symbol,
        "direction": "long" if c.direction > 0 else "short",
        "headline": c.headline,
        "setup": c.setup,
        "outcome": c.status,
        "theoretical_r": f"{c.theoretical_r:+.2f}",
        "targets_hit": f"{c.targets_hit} of {len(c.targets)}",
        "S": f"{c.s:+.2f}",
        "T": f"{c.t:+.2f}",
        "score": f"{c.score:+.2f}",
        "evidence_grade": c.evidence_grade,
        "late": "yes" if c.late else "no",
        "reaction_state": m["reaction_state"],
        "move_since_news_atr": _f(m["move_atr"], "+.1f"),
        "abnormal_vs_nifty_atr": _f(m["abnormal_nifty_atr"], "+.1f"),
        "market_bias": c.bias_label,
        "regime": c.regime,
        "news_at": hhmm(m["published_at"]),
        "card_at": hhmm(c.approved_at),
        "entry_at": hhmm(c.triggered_at),
        "closed_at": hhmm(c.closed_at),
        "news_to_card_min": _f(m["news_to_card_min"], ".0f"),
        "card_to_entry_min": _f(m["card_to_entry_min"], ".0f"),
        "in_trade_min": _f(m["in_trade_min"], ".0f"),
        "best_move_r": _f(m["mfe_r"], "+.2f"),
        "worst_move_r": _f(m["mae_r"], "+.2f"),
        "nifty_during_trade_pct": _f(m["nifty_pct"], "+.2f"),
        "trader_took_it": None if m["taken"] is None else ("yes" if m["taken"] else "no"),
        "entry_slippage_r": _f(m["slippage_r"], "+.2f"),
        "trader_r": _f(m["actual_r"], "+.2f"),
    }


__all__ = [
    "CAUSES",
    "LOSS_CAUSES",
    "WIN_CAUSES",
    "CardInfo",
    "Fill",
    "facts",
    "kind_of",
    "measure",
    "suggest",
]
