"""Technical strength score T (Spec v2 §8.2): each component scaled to [-1, 1], then weighted.

    VWAP position   (P − VWAP) ÷ (0.3 · ATR)
    EMA trend       (EMA9 − EMA21) ÷ ATR
    RSI momentum    (RSI − 50) ÷ 25; 0 when RSI > 75 or < 25 (overextended)
    Relative volume sign(price change since open) · max(0, min((RVOL − 1) ÷ 2, 1))
    OI buildup      long buildup +1, short covering +0.5, long unwinding −0.5, short buildup −1
    RS vs Nifty     RS% ÷ 1.5%

A component whose input is missing (no futures, no RVOL history yet) scores 0 and is listed in ``missing``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.quant.indicators import OI_STATES


def clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


@dataclass(frozen=True)
class TechInputs:
    price: float
    session_open: float
    vwap: float
    atr: float  # ATR(14, 5-min)
    ema9: float
    ema21: float
    rsi: float
    rvol: float | None
    oi_state: str | None  # long_buildup / short_covering / long_unwinding / short_buildup
    rs_pct: float | None  # vs Nifty since the open


@dataclass
class TechScore:
    t: float
    components: dict[str, float]
    missing: list[str] = field(default_factory=list)


def _ok(x: float | None) -> bool:
    return x is not None and not math.isnan(x)


def components(i: TechInputs, rsi_hi: float = 75, rsi_lo: float = 25) -> tuple[dict[str, float], list[str]]:
    c: dict[str, float] = {}
    missing: list[str] = []
    if _ok(i.atr) and i.atr > 0 and _ok(i.vwap):
        c["vwap"] = clip((i.price - i.vwap) / (0.3 * i.atr))
    else:
        c["vwap"] = 0.0
        missing.append("vwap")
    if _ok(i.atr) and i.atr > 0 and _ok(i.ema9) and _ok(i.ema21):
        c["ema"] = clip((i.ema9 - i.ema21) / i.atr)
    else:
        c["ema"] = 0.0
        missing.append("ema")
    if _ok(i.rsi):
        c["rsi"] = 0.0 if (i.rsi > rsi_hi or i.rsi < rsi_lo) else clip((i.rsi - 50) / 25)
    else:
        c["rsi"] = 0.0
        missing.append("rsi")
    if _ok(i.rvol):
        sign = (i.price > i.session_open) - (i.price < i.session_open)
        c["rvol"] = sign * max(0.0, min((i.rvol - 1) / 2, 1.0))
    else:
        c["rvol"] = 0.0
        missing.append("rvol")
    if i.oi_state in OI_STATES:
        c["oi"] = OI_STATES[i.oi_state]
    else:
        c["oi"] = 0.0
        missing.append("oi")
    if _ok(i.rs_pct):
        c["rs"] = clip(i.rs_pct / 1.5)
    else:
        c["rs"] = 0.0
        missing.append("rs")
    return c, missing


def technical_score(
    i: TechInputs, weights: dict[str, float], rsi_hi: float = 75, rsi_lo: float = 25
) -> TechScore:
    comps, missing = components(i, rsi_hi, rsi_lo)
    t = sum(weights.get(k, 0.0) * v for k, v in comps.items())
    return TechScore(round(clip(t), 4), {k: round(v, 4) for k, v in comps.items()}, missing)
