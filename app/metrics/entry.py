"""Entry modes compared (strategy.entry.shadow), pure: the same plans priced under each entry variant.

Every priced candidate with a battle plan carries, in ``shadow["entry"]``, whether the price ran at least
2R beyond the planned worst fill (``run``) and, per variant, [status, gross R, exit orders, worst fill, R].
Two populations: the cards issued, and every distinct setup (the first candidate of each day, stock and
side) as if issued. Per variant: fills, runs caught, false entries (a fill stopped before TP1), win rate
and R after costs, per fill and per plan (no fill counts 0, so a stricter entry is not flattered).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date

from app.core.config import CostsConfig, StrategyConfig
from app.metrics.costs import NO_TRADE, Trade, default_qty, net_r


@dataclass(frozen=True)
class Priced:
    """One plan's entry variants, read from a candidate."""

    day: date
    symbol: str
    direction: int
    card: bool
    run: bool
    variants: dict[str, list]  # name -> [status, gross R, exit orders, worst fill, R]


@dataclass
class VariantStats:
    name: str
    live: bool
    plans: int = 0
    fills: int = 0
    fill_rate: float | None = None
    runs: int = 0  # plans whose price ran >= 2R
    caught: int = 0  # of those, filled
    capture: float | None = None
    false_entries: int = 0  # fills stopped before TP1
    false_rate: float | None = None  # of fills
    win_rate: float | None = None  # of fills, R after costs > 0
    avg_r: float | None = None  # per fill, after costs
    r_per_plan: float | None = None  # per plan, after costs (no fill = 0)
    total_r: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


def read(c) -> Priced | None:
    """``c``: a Candidate (duck-typed for tests)."""
    e = (c.shadow or {}).get("entry") if isinstance(c.shadow, dict) else None
    if not e or not e.get("variants"):
        return None
    return Priced(c.trading_day, c.symbol, c.direction, c.status == "card", bool(e.get("run")), e["variants"])


def _net(o: list, direction: int, costs: CostsConfig, sc: StrategyConfig) -> float | None:
    status, gross, exits, entry, r = o[0], o[1], o[2], float(o[3]), float(o[4])
    if status in NO_TRADE or gross is None or r <= 0:
        return None
    qty = default_qty(sc.capital, sc.risk_pct["Medium"], r)
    return net_r(costs, Trade(direction, entry, r, qty, float(gross), status, int(exits or 1)))


def compare(rows: Sequence[Priced], names: Sequence[str], live: str, costs: CostsConfig,
            sc: StrategyConfig) -> list[dict]:  # fmt: skip
    out = []
    for name in names:
        st = VariantStats(name, name == live)
        nets: list[float] = []
        for p in rows:
            o = p.variants.get(name)
            if o is None:
                continue
            st.plans += 1
            st.runs += p.run
            net = _net(o, p.direction, costs, sc)
            if net is None:
                continue
            st.fills += 1
            st.caught += p.run
            st.false_entries += o[0] == "sl"
            nets.append(net)
        if st.plans:
            st.fill_rate = round(st.fills / st.plans, 4)
            st.total_r = round(sum(nets), 3)
            st.r_per_plan = round(st.total_r / st.plans, 4)
        if st.runs:
            st.capture = round(st.caught / st.runs, 4)
        if nets:
            st.false_rate = round(st.false_entries / st.fills, 4)
            st.win_rate = round(sum(n > 0 for n in nets) / len(nets), 4)
            st.avg_r = round(sum(nets) / len(nets), 4)
        out.append(st.as_dict())
    return out


def setups(rows: Sequence[Priced]) -> list[Priced]:
    """One plan per day, stock and side: the first one (rows in time order)."""
    seen: set[tuple] = set()
    out = []
    for p in rows:
        k = (p.day, p.symbol, p.direction)
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


__all__ = ["Priced", "VariantStats", "compare", "read", "setups"]
