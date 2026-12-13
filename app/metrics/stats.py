"""Performance statistics in R (Spec v2 §14.2 weekly review, §14.3 gates), pure."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date

from app.core.config import GatesConfig


@dataclass(frozen=True)
class Outcome:
    """One trade (a card or a baseline pick) that was entered; R after costs."""

    day: date
    symbol: str
    direction: int
    r: float
    status: str
    key: str = ""  # what it is grouped by in breakdowns
    gross_r: float | None = None


@dataclass
class Perf:
    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float | None = None
    avg_win: float | None = None
    avg_loss: float | None = None
    expectancy: float | None = None
    gross_expectancy: float | None = None
    profit_factor: float | None = None
    total_r: float = 0.0
    max_drawdown: float = 0.0
    max_consecutive_losses: int = 0
    equity: list[tuple[str, float]] = field(default_factory=list)  # (day, cumulative R) per trade

    def as_dict(self, curve: bool = True) -> dict:
        d = asdict(self)
        if not curve:
            d.pop("equity")
        return d


def perf(outs: Sequence[Outcome]) -> Perf:
    p = Perf(trades=len(outs))
    if not outs:
        return p
    rs = [o.r for o in outs]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    p.wins, p.losses = len(wins), len(losses)
    p.win_rate = round(len(wins) / len(rs), 4)
    p.avg_win = round(sum(wins) / len(wins), 4) if wins else None
    p.avg_loss = round(sum(losses) / len(losses), 4) if losses else None
    p.expectancy = round(sum(rs) / len(rs), 4)
    gross = [o.gross_r for o in outs if o.gross_r is not None]
    p.gross_expectancy = round(sum(gross) / len(gross), 4) if gross else None
    neg = -sum(r for r in rs if r < 0)
    p.profit_factor = round(sum(wins) / neg, 3) if neg > 0 else None
    cum = peak = dd = 0.0
    streak = 0
    for o in outs:
        cum += o.r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        streak = streak + 1 if o.r <= 0 else 0
        p.max_consecutive_losses = max(p.max_consecutive_losses, streak)
        p.equity.append((o.day.isoformat(), round(cum, 4)))
    p.total_r, p.max_drawdown = round(cum, 4), round(dd, 4)
    return p


def by_month(outs: Sequence[Outcome]) -> dict[str, Perf]:
    months: dict[str, list[Outcome]] = {}
    for o in outs:
        months.setdefault(o.day.strftime("%Y-%m"), []).append(o)
    return {m: perf(v) for m, v in sorted(months.items())}


def breakdown(outs: Sequence[Outcome]) -> dict[str, Perf]:
    cells: dict[str, list[Outcome]] = {}
    for o in outs:
        cells.setdefault(o.key or "n/a", []).append(o)
    return {k: perf(v) for k, v in sorted(cells.items())}


@dataclass
class Gate:
    name: str
    target: str
    value: str
    passed: bool


def gates(g: GatesConfig, system: Perf, months: dict[str, Perf], technical: Perf | None) -> list[Gate]:
    """Go-live gates on paper results after costs (Spec v2 §14.3 plus the HLD §10.2 baseline gate)."""
    e, pf = system.expectancy, system.profit_factor
    last3 = list(months.values())[-3:]
    pos = sum(1 for m in last3 if (m.expectancy or 0) > 0)
    out = [
        Gate("Sample size", f"≥ {g.min_trades} trades", str(system.trades), system.trades >= g.min_trades),
        Gate("Expectancy after costs", f"> +{g.min_expectancy_r} R", _r(e),
             e is not None and e > g.min_expectancy_r),
        Gate("Profit factor", f"> {g.min_profit_factor}", "–" if pf is None else f"{pf:.2f}",
             pf is not None and pf > g.min_profit_factor),
        Gate("Max drawdown", f"< {g.max_drawdown_r} R", f"{system.max_drawdown:.2f} R",
             system.trades > 0 and system.max_drawdown < g.max_drawdown_r),
        Gate("Stability", f"positive in ≥ {g.positive_months} of the last 3 months", f"{pos} of {len(last3)}",
             len(last3) >= 3 and pos >= g.positive_months),
    ]  # fmt: skip
    te = technical.expectancy if technical else None
    diff = None if e is None or te is None else e - te
    ok = diff is not None and diff >= g.beat_technical_r
    out.append(Gate("Beats technical-only", f"by ≥ {g.beat_technical_r} R", _r(diff), ok))
    return out


def _r(x: float | None) -> str:
    return "–" if x is None else f"{x:+.2f} R"


__all__ = ["Gate", "Outcome", "Perf", "breakdown", "by_month", "gates", "perf"]
