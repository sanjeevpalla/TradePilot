"""Battle plan and position size (Spec v2 §9.3, §9.4), pure. Long rules; Short is the mirror.

R is measured from the worst fill in the entry zone (the top of the zone for a Long), so the risk on the
card is the most the trader can lose at the stop, whatever the fill inside the zone.

Targets are a ladder in R: TP1 at ``tp1_r`` (2R), then one every ``tp_step_r`` (0.5R). The ladder ends at
the last step below the next chart level (PDH, R1, R2, CPR top for a Long) beyond TP1, or after
``max_targets``. The zone is at most ``max_zone_r`` (0.5R) deep from the worst fill: a pullback zone
(EMA9 to VWAP) wider than the stop distance would otherwise hold the stop. An equal part of the position
is booked at each target and the stop trails one step behind (to entry after TP1, to the previous
target after each next one). A level between the price and TP1 blocks the trade (``blocked_by``; veto 11
rejects it). Levels the price has already crossed are behind it and do not count.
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
    targets: list[float]  # TP1, TP2, ... in order; an equal part of the position at each
    targets_basis: str  # what ended the ladder: "R2 at 3.2R" or "max 6"
    blocked_by: str | None  # a level between the price and TP1, e.g. "PDH at 1.4R"
    r: float  # per share, from the worst fill
    sl_pct: float  # R as % of the worst fill
    valid_until: datetime
    force_exit_at: datetime
    entry_from: datetime | None = None  # no fill before: the close of the candle in progress at the card


def entry_start(t: datetime, minutes: int, tz: ZoneInfo) -> datetime:
    """When a card issued at ``t`` may first fill: the close of the ``minutes`` candle in progress at ``t``
    (09:35:02 → 09:40 for 5), or ``t`` itself for 0. Candles are counted from midnight IST, so 1, 3, 5 and
    15 line up with the session's candles from 09:15."""
    if minutes <= 0:
        return t
    local = t.astimezone(tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    n = int((local - midnight).total_seconds() // (minutes * 60)) + 1
    return (midnight + timedelta(minutes=n * minutes)).astimezone(t.tzinfo)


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
    # opening range: ``indicators.opening_range`` gives (high, low); read it by value, not by position
    or_low, or_high = (min(tech.opening_range), max(tech.opening_range)) if tech.opening_range else (0.0, 0.0)
    loud = tech.rvol is not None and tech.rvol >= cfg.breakout_rvol
    if direction > 0 and tech.opening_range and price > or_high and loud:
        setup, lo, hi = "breakout", or_high, or_high + cfg.breakout_zone_atr * atr
    elif direction < 0 and tech.opening_range and price < or_low and loud:
        setup, lo, hi = "breakout", or_low - cfg.breakout_zone_atr * atr, or_low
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
        levels = [("PDH", lv.pdh), ("R1", lv.r1), ("R2", lv.r2), ("CPR top", max(lv.tc, lv.bc))] if lv else []
    else:
        worst = lo
        sl = worst + cfg.sl_atr * atr
        if tech.swing_high is not None and tech.swing_high > hi:
            sl = min(sl, tech.swing_high + cfg.swing_buffer_atr * atr)
        sl = tick_round(sl, tick, "up")
        r = sl - worst
        levels = (
            [("PDL", lv.pdl), ("S1", lv.s1), ("S2", lv.s2), ("CPR bottom", min(lv.tc, lv.bc))] if lv else []
        )
    if r <= 0:
        return None
    if cfg.max_zone_r > 0:  # keep every fill in the zone well above the stop (below it for a Short)
        if direction > 0:
            lo = max(lo, tick_round(hi - cfg.max_zone_r * r, tick, "up"))
        else:
            hi = min(hi, tick_round(lo + cfg.max_zone_r * r, tick, "down"))
    targets, basis, blocked = ladder(direction, worst, r, price, levels, cfg, tick)
    local = t.astimezone(tz)
    force = datetime.combine(local.date(), cfg.force_exit, tz)
    return Plan(setup, lo, hi, sl, targets, basis, blocked, round(r, 4), round(r / worst * 100, 3),
                min(t + timedelta(minutes=cfg.valid_min), force), force,
                entry_start(t, cfg.entry_after_candle_min, tz))  # fmt: skip


def ladder(
    direction: int, worst: float, r: float, price: float, levels: list[tuple[str, float]], cfg: PlanConfig,
    tick: float,
) -> tuple[list[float], str, str | None]:  # fmt: skip
    """(targets, what ended the ladder, the level blocking TP1 or None)."""
    d = direction
    steps = [cfg.tp1_r + i * cfg.tp_step_r for i in range(cfg.max_targets)]
    prices = [worst + d * k * r for k in steps]
    ref = max(worst, price) if d > 0 else min(worst, price)  # levels already crossed are behind the price
    ahead = sorted(((n, x) for n, x in levels if d * (x - ref) > tick / 2), key=lambda nx: d * nx[1])
    first = ahead[0] if ahead else None
    blocked = None
    if first is not None and d * (first[1] - prices[0]) < -tick / 2:
        blocked = f"{first[0]} at {d * (first[1] - worst) / r:.1f}R"
    beyond = next((nx for nx in ahead if d * (nx[1] - prices[0]) >= -tick / 2), None)
    if beyond is None:
        n, basis = len(steps), f"max {len(steps)}"
    else:
        n = max(1, sum(1 for p in prices if d * (beyond[1] - p) >= -tick / 2))
        basis = f"{beyond[0]} at {d * (beyond[1] - worst) / r:.1f}R"
    return [tick_round(p, tick) for p in prices[:n]], basis, blocked


@dataclass
class Size:
    qty: int
    risk_pct: float
    risk_amount: float  # qty x R
    capped_by: str | None  # risk / margin / liquidity / pool_share / capital
    free: float | None = None  # capital pool left when sized (None: no pool)


def pool_slots(sc: StrategyConfig) -> int:
    """The day's trade slots the pool is split into (pool_split): max_taken with card_limit taken, else one
    card a side x cards_per_side."""
    return max(1, sc.max_taken if sc.card_limit == "taken" else 2 * sc.cards_per_side)


def position_size(
    plan: Plan,
    direction: int,
    conviction: str,
    cfg: StrategyConfig,
    *,
    reduced: bool,
    avg_5m_value: float | None,
    free: float | None = None,
    share: float | None = None,
) -> Size:
    """Qty = floor(capital x r / R), capped by MIS margin, 1% of the average 5-minute traded value and,
    with a capital pool, by the card's share of it (``share``, Rs: pool / trade slots, with pool_split) and
    by what the open trades leave of it (``free``, Rs of position value)."""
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
    if share is not None:
        cap = math.floor(max(share, 0.0) / worst)
        if cap < qty:
            qty, by = cap, "pool_share"
    if free is not None:
        cap = math.floor(max(free, 0.0) / worst)
        if cap < qty:
            qty, by = cap, "capital"
    qty = max(qty, 0)
    return Size(qty, r_pct, round(qty * plan.r, 2), by, None if free is None else round(free, 2))
