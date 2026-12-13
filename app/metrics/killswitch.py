"""Kill switch (HLD §10.2), pure: should new cards pause, given the closed live cards so far?

Uses every closed card, taken or skipped, by its theoretical R after costs, oldest first. Triggers:
rolling expectancy over the last ``window`` cards below 0 (only once there are ``window`` of them),
drawdown from the equity peak above ``max_drawdown_r``, or the last ``consecutive_sl`` cards all stopped out
(across days).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.core.config import KillSwitchConfig


@dataclass(frozen=True)
class Closed:
    r: float
    status: str


def rolling(cards: Sequence[Closed], window: int) -> dict:
    last = list(cards)[-window:]
    cum = peak = dd = 0.0
    for c in cards:
        cum += c.r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    streak = 0
    for c in reversed(cards):
        if c.status != "sl":
            break
        streak += 1
    return {
        "closed": len(cards),
        "window": len(last),
        "expectancy": round(sum(c.r for c in last) / len(last), 4) if last else None,
        "drawdown": round(peak - cum, 4),
        "max_drawdown": round(dd, 4),
        "consecutive_sl": streak,
    }


def should_pause(cards: Sequence[Closed], k: KillSwitchConfig) -> tuple[str | None, dict]:
    m = rolling(cards, k.window)
    if not k.enabled:
        return None, m
    if m["window"] >= k.window and m["expectancy"] is not None and m["expectancy"] < 0:
        return f"rolling expectancy {m['expectancy']:+.2f} R over the last {k.window} cards", m
    if m["drawdown"] > k.max_drawdown_r:
        return f"drawdown {m['drawdown']:.1f} R from the equity peak (limit {k.max_drawdown_r:g} R)", m
    if m["consecutive_sl"] >= k.consecutive_sl:
        return f"{m['consecutive_sl']} stop-losses in a row", m
    return None, m


__all__ = ["Closed", "rolling", "should_pause"]
