"""Veto chain (Spec v2 §10; HLD §5.5), pure. Ordered and short-circuit: the first reject ends the chain.

Each veto returns pass, reject, or modify (a size or conviction change), with the values that decided it,
so the dashboard can show why a candidate was stopped and the weekly report can price each veto (§10.2).
Long rules; Short is the mirror.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.config import StrategyConfig, VetoConfig
from app.quant.service import Technicals
from app.strategy.plan import Plan

NAMES = {
    1: "time_out", 2: "daily_loss_limit", 3: "macro", 4: "directionless", 5: "event_risk", 6: "liquidity",
    7: "circuit_ban", 8: "divergence", 9: "derivative_oi", 10: "bias_conflict", 11: "plan_quality",
}  # fmt: skip


@dataclass
class VetoResult:
    n: int
    name: str
    action: str  # pass / reject / modify / off (switched off in settings)
    reason: str = ""
    values: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class MarketState:
    t: datetime
    bias_label: str | None
    stops_today: int
    loss_r_today: float
    nifty_adx5: float | None
    first_hour_range_pct: float | None
    paused: str | None = None  # kill switch (HLD §10.2): no new card while set; the reason
    guard: str | None = None  # system guard (HLD §11): no new card while set; the reasons
    conviction_cap: str | None = None  # LLM down or no geo-risk flag (HLD §11): High capped at Medium; why


@dataclass
class TickerState:
    symbol: str
    direction: int
    score: float
    tech: Technicals
    plan: Plan | None
    price: float
    adv_cr: float | None = None
    in_ban: bool = False
    surveillance: str | None = None  # ASM / GSM stage
    band: tuple[float, float] | None = None  # (lower, upper) price band when known
    spread_pct: float | None = None
    results_today: bool = False


def _r(n: int, action: str = "pass", reason: str = "", **values) -> VetoResult:
    return VetoResult(n, NAMES[n], action, reason, values)


def run_vetoes(
    m: MarketState, k: TickerState, vc: VetoConfig, sc: StrategyConfig, tz: ZoneInfo
) -> list[VetoResult]:
    """All results up to and including the first reject."""
    out: list[VetoResult] = []
    for n, fn in CHAIN:
        if n in vc.disabled:
            out.append(_r(n, "off", "switched off in settings"))
            continue
        res = fn(m, k, vc, sc, tz)
        out.append(res)
        if res.action == "reject":
            break
    return out


def v1_time(m, k, vc, sc, tz) -> VetoResult:
    now = m.t.astimezone(tz).time()
    if now < vc.start or now > vc.end:
        return _r(1, "reject", f"outside {vc.start:%H:%M}-{vc.end:%H:%M} IST", time=f"{now:%H:%M}")
    return _r(1)


def v2_daily_loss(m, k, vc, sc, tz) -> VetoResult:
    if m.stops_today >= sc.max_stops or m.loss_r_today >= sc.max_loss_r:
        return _r(2, "reject", "daily loss limit reached: no more cards today", stops=m.stops_today,
                  loss_r=round(m.loss_r_today, 2))  # fmt: skip
    return _r(2)


def v3_macro(m, k, vc, sc, tz) -> VetoResult:
    if m.bias_label == "risk_off":
        return _r(3, "reject", "market bias is risk-off: No-Trade Day", bias=m.bias_label)
    if m.bias_label is None:
        return _r(3, reason="no market bias run yet today")
    return _r(3)


def v4_directionless(m, k, vc, sc, tz) -> VetoResult:
    adx, rng = m.nifty_adx5, m.first_hour_range_pct
    if adx is None or rng is None:
        return _r(4, reason="Nifty candles missing: not judged")
    if adx < vc.directionless_adx and rng < vc.directionless_range_pct:
        why = "directionless market: half size, High conviction only"
        return _r(4, "modify", why, nifty_adx=round(adx, 1), first_hour_range_pct=round(rng, 3))
    return _r(4)


def v5_event(m, k, vc, sc, tz) -> VetoResult:
    w = timedelta(minutes=vc.event_window_min)
    near = [e.label for e in vc.event_windows if e.at - w <= m.t <= e.end + w]
    if near:
        return _r(5, "reject", f"within {vc.event_window_min:g} min of {', '.join(near)}", events=near)
    if k.results_today:
        return _r(5, "reject", "results due today", symbol=k.symbol)
    return _r(5)


def v6_liquidity(m, k, vc, sc, tz) -> VetoResult:
    if k.adv_cr is not None and k.adv_cr < vc.min_adv_cr:
        return _r(
            6, "reject", f"average traded value Rs {k.adv_cr:.0f} cr < {vc.min_adv_cr:g} cr", adv_cr=k.adv_cr
        )
    if k.spread_pct is not None and k.spread_pct > vc.max_spread_pct:
        return _r(
            6, "reject", f"bid-ask spread {k.spread_pct:.3f}% > {vc.max_spread_pct}%", spread_pct=k.spread_pct
        )
    notes = [x for x, v in (("traded value", k.adv_cr), ("spread", k.spread_pct)) if v is None]
    return _r(6, reason=f"{' and '.join(notes)} not recorded" if notes else "")


def v7_circuit_ban(m, k, vc, sc, tz) -> VetoResult:
    if k.in_ban:
        return _r(7, "reject", "in the F&O ban list")
    if k.surveillance:
        return _r(7, "reject", f"under surveillance ({k.surveillance})")
    if k.band:
        lo, hi = k.band
        edge = hi if k.direction > 0 else lo
        gap = abs(edge - k.price) / k.price * 100
        if gap < vc.circuit_pct:
            return _r(7, "reject", f"{gap:.2f}% from the price band", band=list(k.band), price=k.price)
        return _r(7)
    return _r(7, reason="price band not recorded")


def v8_divergence(m, k, vc, sc, tz) -> VetoResult:
    t = k.tech
    if k.direction > 0:
        checks = [
            ("price below VWAP", k.price < t.vwap),
            ("EMA9 below EMA21", t.ema9 < t.ema21),
            (f"RSI {t.rsi:.0f} > {vc.rsi_long_max:g}", t.rsi > vc.rsi_long_max),
        ]
    else:
        checks = [
            ("price above VWAP", k.price > t.vwap),
            ("EMA9 above EMA21", t.ema9 > t.ema21),
            (f"RSI {t.rsi:.0f} < {vc.rsi_short_min:g}", t.rsi < vc.rsi_short_min),
        ]
    bad = [x for x, hit in checks if hit]
    if bad:
        vals = {"price": k.price, "vwap": t.vwap, "ema9": t.ema9, "ema21": t.ema21, "rsi": t.rsi}
        return _r(8, "reject", "; ".join(bad), **vals)
    return _r(8)


def v9_derivative(m, k, vc, sc, tz) -> VetoResult:
    st = k.tech.oi_state
    against = "short_buildup" if k.direction > 0 else "long_buildup"
    if st == against:
        return _r(9, "reject", f"futures show {st.replace('_', ' ')}", oi_state=st)
    return _r(9, reason="" if st else "no futures OI change")


def v10_bias(m, k, vc, sc, tz) -> VetoResult:
    against = "bearish" if k.direction > 0 else "bullish"
    if m.bias_label == against:
        if abs(k.score) < sc.high_at:
            return _r(10, "reject", f"{'Long' if k.direction > 0 else 'Short'} on a {against} day needs "
                      f"|Score| >= {sc.high_at}", score=round(k.score, 3), bias=m.bias_label)  # fmt: skip
        return _r(10, "modify", "against the day's bias: conviction one step lower", bias=m.bias_label)
    return _r(10)


def v11_plan(m, k, vc, sc, tz) -> VetoResult:
    p = k.plan
    if p is None:
        return _r(11, "reject", "no battle plan (no ATR)")
    if p.sl_pct > sc.plan.max_sl_pct:
        return _r(11, "reject", f"stop {p.sl_pct:.2f}% away > {sc.plan.max_sl_pct}%", sl_pct=p.sl_pct)
    if p.blocked_by:
        return _r(11, "reject", f"{p.blocked_by} blocks TP1 at {sc.plan.tp1_r:g}R", blocked_by=p.blocked_by)
    return _r(11)


CHAIN = [
    (1, v1_time), (2, v2_daily_loss), (3, v3_macro), (4, v4_directionless), (5, v5_event), (6, v6_liquidity),
    (7, v7_circuit_ban), (8, v8_divergence), (9, v9_derivative), (10, v10_bias), (11, v11_plan),
]  # fmt: skip
