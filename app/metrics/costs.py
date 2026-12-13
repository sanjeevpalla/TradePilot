"""Costs of one intraday trade in rupees and in R (Spec v2 §14.1), pure.

The theoretical result already uses the worst fill in the entry zone. On top: slippage of
``slippage_pct`` on each side, and the charges of every executed order (brokerage per order, STT on the
sell side, exchange and SEBI charges on both, stamp duty on the buy side, GST on brokerage + exchange +
SEBI). Exits: two orders when half was booked at TP1, else one. The average exit price is the one that
gives the gross R, so ``net_r`` is exact for one exit and close for two.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import CostsConfig

SPLIT_EXIT = ("tp2", "break_even")  # half at TP1, the rest later: two exit orders
NO_TRADE = ("expired", "no_data", "new")


@dataclass(frozen=True)
class Trade:
    direction: int
    entry: float  # worst fill in the zone
    r: float  # per share
    qty: int
    gross_r: float
    status: str


def charges(
    c: CostsConfig, direction: int, entry: float, exit_avg: float, qty: int, exit_orders: int
) -> float:
    buy, sell = (entry, exit_avg) if direction > 0 else (exit_avg, entry)
    buy_v, sell_v = buy * qty, sell * qty
    entry_v = entry * qty
    exit_v = exit_avg * qty
    brokerage = min(c.brokerage_max, entry_v * c.brokerage_pct / 100)
    brokerage += exit_orders * min(c.brokerage_max, exit_v / exit_orders * c.brokerage_pct / 100)
    turnover = buy_v + sell_v
    exchange = turnover * c.exchange_pct / 100
    sebi = turnover * c.sebi_per_crore / 1e7
    stt = sell_v * c.stt_sell_pct / 100
    stamp = buy_v * c.stamp_buy_pct / 100
    gst = (brokerage + exchange + sebi) * c.gst_pct / 100
    return brokerage + exchange + sebi + stt + stamp + gst


def net_r(c: CostsConfig, t: Trade) -> float:
    """R after slippage and charges; 0 for a card whose entry never came."""
    if t.status in NO_TRADE or t.r <= 0 or t.qty < 1:
        return 0.0
    exit_avg = t.entry + t.direction * t.gross_r * t.r
    slip_r = c.slippage_pct / 100 * (t.entry + exit_avg) / t.r
    cost = charges(c, t.direction, t.entry, exit_avg, t.qty, 2 if t.status in SPLIT_EXIT else 1)
    return round(t.gross_r - slip_r - cost / (t.qty * t.r), 4)


def default_qty(capital: float, risk_pct: float, r: float) -> int:
    """Shares for a plan with no card (baselines, counterfactuals): the Medium-conviction risk."""
    return max(1, int(capital * risk_pct / 100 // r)) if r > 0 else 0


__all__ = ["NO_TRADE", "Trade", "charges", "default_qty", "net_r"]
