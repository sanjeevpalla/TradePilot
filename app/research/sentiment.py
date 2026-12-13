"""Sentiment score S per ticker (Spec v2 §7.4), recomputed at read time because it decays continuously.

    cluster = d · m · n · w_max
    c       = min(1, 0.5 + 0.15 · log2(1 + k))
    S       = clip(Σ cluster · c · 0.5^(t / h), -1, 1)

t is the minutes since the first report; overnight news (published outside the session) is aged from the
next session open, 09:15, not from its publish time.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def corroboration(k: int) -> float:
    return min(1.0, 0.5 + 0.15 * math.log2(1 + max(k, 1)))


def cluster_value(direction: int, materiality: float, novelty: float, w_max: float) -> float:
    return direction * materiality * novelty * w_max


def age_start(
    first_report: datetime,
    tz: ZoneInfo,
    market_open: time,
    market_close: time,
    is_trading_day: Callable[[date], bool],
) -> datetime:
    """When the clock starts for decay: the first report if inside a session, else the next session open."""
    local = first_report.astimezone(tz)
    d = local.date()
    if is_trading_day(d) and market_open <= local.time() < market_close:
        return first_report
    if not (is_trading_day(d) and local.time() < market_open):
        d += timedelta(days=1)
        for _ in range(15):
            if is_trading_day(d):
                break
            d += timedelta(days=1)
    return datetime.combine(d, market_open, tz)


def decay(minutes: float, half_life_min: float) -> float:
    return 0.5 ** (max(minutes, 0.0) / half_life_min)


@dataclass(frozen=True)
class Contribution:
    cluster_id: int
    version: int
    headline: str
    event_type: str
    direction: int
    value: float  # d·m·n·w_max
    corroboration: float  # c
    decay: float
    contribution: float  # value · c · decay
    evidence_grade: str | None
    age_min: float


@dataclass
class TickerSentiment:
    symbol: str
    s: float = 0.0
    contributions: list[Contribution] = field(default_factory=list)

    @property
    def strongest(self) -> Contribution | None:
        return max(self.contributions, key=lambda c: abs(c.contribution), default=None)


@dataclass(frozen=True)
class Component:
    """One cluster version's input to S for one ticker."""

    cluster_id: int
    version: int
    symbol: str
    headline: str
    event_type: str
    direction: int
    materiality: float
    novelty: float
    w_max: float
    k: int
    starts: datetime  # age_start of the cluster
    evidence_grade: str | None


def score(components: Iterable[Component], now: datetime, half_life_min: float) -> dict[str, TickerSentiment]:
    out: dict[str, TickerSentiment] = {}
    for comp in components:
        if comp.direction == 0 or comp.starts > now + timedelta(days=1):
            continue
        age = max((now - comp.starts).total_seconds() / 60, 0.0)
        v = cluster_value(comp.direction, comp.materiality, comp.novelty, comp.w_max)
        c = corroboration(comp.k)
        dk = decay(age, half_life_min)
        ts = out.setdefault(comp.symbol, TickerSentiment(comp.symbol))
        ts.contributions.append(
            Contribution(
                comp.cluster_id,
                comp.version,
                comp.headline,
                comp.event_type,
                comp.direction,
                round(v, 4),
                round(c, 4),
                round(dk, 4),
                round(v * c * dk, 4),
                comp.evidence_grade,
                round(age, 1),
            )  # fmt: skip
        )
    for ts in out.values():
        ts.s = round(max(-1.0, min(1.0, sum(c.contribution for c in ts.contributions))), 4)
        ts.contributions.sort(key=lambda c: -abs(c.contribution))
    return out
