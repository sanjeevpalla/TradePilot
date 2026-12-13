"""Battle plan and position size (Spec v2 §9.3, §9.4), pure. Long rules; Short is the mirror.

R is measured from the worst fill in the entry zone (the top of the zone for a Long), so the risk on the
card is the most the trader can lose at the stop, whatever the fill inside the zone.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.config import PlanConfig, StrategyConfig
from app.quant.service import Technicals


@dataclass
class Plan:
    setup: str  # pullback / breakout
    entry_low: float
    entry_high: float
    sl: float
    tp1: float
    tp2: float
    tp2_basis: str  # PDH / R1 / CPR top / 2R cap (Short: PDL / S1 / CPR bottom)
    tp2_capped: bool  # no level at >= 1.5R: TP2 = 2R and conviction one step lower
    r: float  # per share, from the worst fill
    sl_pct: float  # R as % of the worst fill
    valid_until: datetime
    force_exit_at: datetime


def tick_round(x: float, tick: float, mode: str = "nearest") -> float:
    n = x / tick
    n = math.floor(n + 1e-9) if mode == "down" else math.ceil(n - 1e-9) if mode == "up" else round(n)
    return round(n * tick, 4)


def battle_plan(
    tech: Technicals,
    direction: int,
    price: float,
    t: datetime,
    cfg: PlanConfig,
    tz: ZoneInfo,
    tick: float = 0.05,
) -> Plan | None:
    """None when the chart gives no usable ATR."""
    atr = tech.atr
    if not atr or atr <= 0 or math.isnan(atr):
        return None
    lo_ref, hi_ref = sorted((tech.ema9, tech.vwap))
    orng = tech.opening_range
    loud = tech.rvol is not None and tech.rvol >= cfg.breakout_rvol
    if direction > 0 and orng and price > orng[1] and loud:
        setup, lo, hi = "breakout", orng[1], orng[1] + cfg.breakout_zone_atr * atr
    elif direction < 0 and orng and price < orng[0] and loud:
        setup, lo, hi = "breakout", orng[0] - cfg.breakout_zone_atr * atr, orng[0]
    else:
        setup, lo, hi = "pullback", lo_ref, hi_ref
    lo, hi = tick_round(lo, tick, "down"), tick_round(hi, tick, "up")
    if hi - lo < tick:
        hi = lo + tick

    lv = tech.levels
    if direction > 0:
        worst = hi
        sl = worst - cfg.sl_atr * atr
        if tech.swing_low is not None and tech.swing_low < lo:
            sl = max(sl, tech.swing_low - cfg.swing_buffer_atr * atr)  # the tighter stop
        sl = tick_round(sl, tick, "down")
        r = worst - sl
        levels = [("PDH", lv.pdh), ("R1", lv.r1), ("CPR top", max(lv.tc, lv.bc))] if lv else []
        far = [(name, x) for name, x in levels if x >= worst + cfg.tp2_min_r * r]
        pick = min(far, key=lambda nx: nx[1]) if far else None
    else:
        worst = lo
        sl = worst + cfg.sl_atr * atr
        if tech.swing_high is not None and tech.swing_high > hi:
            sl = min(sl, tech.swing_high + cfg.swing_buffer_atr * atr)
        sl = tick_round(sl, tick, "up")
        r = sl - worst
        levels = [("PDL", lv.pdl), ("S1", lv.s1), ("CPR bottom", min(lv.tc, lv.bc))] if lv else []
        far = [(name, x) for name, x in levels if x <= worst - cfg.tp2_min_r * r]
        pick = max(far, key=lambda nx: nx[1]) if far else None
    if r <= 0:
        return None
    tp1 = tick_round(worst + direction * r, tick)
    if pick:
        tp2, basis, capped = tick_round(pick[1], tick), pick[0], False
    else:
        tp2, basis, capped = tick_round(worst + direction * cfg.tp2_cap_r * r, tick), "2R cap", True
    local = t.astimezone(tz)
    force = datetime.combine(local.date(), cfg.force_exit, tz)
    return Plan(setup, lo, hi, sl, tp1, tp2, basis, capped, round(r, 4), round(r / worst * 100, 3),
                min(t + timedelta(minutes=cfg.valid_min), force), force)  # fmt: skip


@dataclass
class Size:
    qty: int
    risk_pct: float
    risk_amount: float  # qty x R
    capped_by: str | None  # risk / margin / liquidity


def position_size(
    plan: Plan,
    direction: int,
    conviction: str,
    cfg: StrategyConfig,
    *,
    reduced: bool,
    avg_5m_value: float | None,
) -> Size:
    """Qty = floor(capital x r / R), capped by MIS margin and 1% of the average 5-minute traded value."""
    worst = plan.entry_high if direction > 0 else plan.entry_low
    r_pct = cfg.risk_pct[conviction] / (2 if reduced else 1)
    qty, by = math.floor(cfg.capital * r_pct / 100 / plan.r), "risk"
    margin = math.floor(cfg.capital * cfg.mis_leverage / worst)
    if margin < qty:
        qty, by = margin, "margin"
    if avg_5m_value:
        liq = math.floor(avg_5m_value * cfg.liquidity_cap_pct / 100 / worst)
        if liq < qty:
            qty, by = liq, "liquidity"
    qty = max(qty, 0)
    return Size(qty, r_pct, round(qty * plan.r, 2), by)
