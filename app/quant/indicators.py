"""Technical indicators (Spec v2 §8.1), vectorized with numpy, following TradingView's definitions so values
match its charts within ±0.5% on the same candles (Spec v2 §8.1 release rule):

- EMA: alpha = 2 / (n + 1), seeded with the first value (``ta.ema``).
- RMA (Wilder): alpha = 1 / n, seeded with the simple mean of the first n values (``ta.rma``); used by RSI,
  ATR and ADX.
- ATR: RMA of the true range; the first bar's true range is high - low.

Arrays are float64, oldest first. Values before an indicator is defined are NaN.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

F = NDArray[np.float64]


def _a(x: ArrayLike) -> F:
    return np.asarray(x, dtype=np.float64)


def ema(x: ArrayLike, n: int) -> F:
    x = _a(x)
    out = np.full_like(x, np.nan)
    if x.size == 0:
        return out
    alpha = 2.0 / (n + 1)
    out[0] = x[0]
    for i in range(1, x.size):
        out[i] = alpha * x[i] + (1 - alpha) * out[i - 1]
    return out


def rma(x: ArrayLike, n: int) -> F:
    x = _a(x)
    out = np.full_like(x, np.nan)
    if x.size < n:
        return out
    out[n - 1] = x[:n].mean()
    for i in range(n, x.size):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def true_range(h: ArrayLike, lo: ArrayLike, c: ArrayLike) -> F:
    h, lo, c = _a(h), _a(lo), _a(c)
    prev = np.concatenate(([np.nan], c[:-1]))
    tr = np.fmax(h - lo, np.fmax(np.abs(h - prev), np.abs(lo - prev)))
    if tr.size:
        tr[0] = h[0] - lo[0]
    return tr


def atr(h: ArrayLike, lo: ArrayLike, c: ArrayLike, n: int = 14) -> F:
    return rma(true_range(h, lo, c), n)


def rsi(c: ArrayLike, n: int = 14) -> F:
    c = _a(c)
    out = np.full_like(c, np.nan)
    if c.size <= n:
        return out
    d = np.diff(c)
    up = rma(np.maximum(d, 0), n)
    down = rma(np.maximum(-d, 0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(down == 0, 100.0, np.where(up == 0, 0.0, 100 - 100 / (1 + up / down)))
    out[1:] = np.where(np.isnan(up), np.nan, r)
    return out


def dmi(h: ArrayLike, lo: ArrayLike, c: ArrayLike, n: int = 14) -> tuple[F, F, F]:
    """``ta.dmi``: (+DI, -DI, ADX) with DI length = ADX smoothing = n."""
    h, lo = _a(h), _a(lo)
    up = np.concatenate(([np.nan], np.diff(h)))
    down = np.concatenate(([np.nan], -np.diff(lo)))
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    plus_dm[0] = minus_dm[0] = 0.0
    tr = rma(true_range(h, lo, c), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus = 100 * rma(plus_dm, n) / tr
        minus = 100 * rma(minus_dm, n) / tr
        s = plus + minus
        dx = np.abs(plus - minus) / np.where(s == 0, 1, s)
    out = np.full_like(h, np.nan)
    ok = ~np.isnan(dx)
    if ok.any():
        first = int(np.argmax(ok))
        out[first:] = 100 * rma(dx[first:], n)
    return plus, minus, out


def adx(h: ArrayLike, lo: ArrayLike, c: ArrayLike, n: int = 14) -> F:
    """``ta.dmi`` ADX with DI length = ADX smoothing = n."""
    return dmi(h, lo, c, n)[2]


def vwap(h: ArrayLike, lo: ArrayLike, c: ArrayLike, v: ArrayLike) -> F:
    """Session-anchored VWAP on (high + low + close) / 3; pass one session's bars (resets at 09:15)."""
    tp = (_a(h) + _a(lo) + _a(c)) / 3
    vol = _a(v)
    cv = np.cumsum(vol)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(cv > 0, np.cumsum(tp * vol) / cv, tp)


def pivots(h: ArrayLike, lo: ArrayLike, k: int = 2) -> tuple[list[int], list[int]]:
    """Fractal swing highs and lows: strictly above (below) the k bars on each side."""
    h, lo = _a(h), _a(lo)
    highs, lows = [], []
    for i in range(k, h.size - k):
        win_h = np.concatenate((h[i - k : i], h[i + 1 : i + k + 1]))
        win_l = np.concatenate((lo[i - k : i], lo[i + 1 : i + k + 1]))
        if h[i] > win_h.max():
            highs.append(i)
        if lo[i] < win_l.min():
            lows.append(i)
    return highs, lows


@dataclass(frozen=True)
class DailyLevels:
    pdh: float
    pdl: float
    pdc: float
    pivot: float
    bc: float  # CPR bottom central
    tc: float  # CPR top central
    r1: float
    r2: float
    s1: float
    s2: float


def daily_levels(pdh: float, pdl: float, pdc: float) -> DailyLevels:
    """Previous day high / low / close, CPR and classic floor pivots."""
    p = (pdh + pdl + pdc) / 3
    bc = (pdh + pdl) / 2
    tc = 2 * p - bc
    return DailyLevels(pdh, pdl, pdc, p, min(bc, tc), max(bc, tc), 2 * p - pdl, p + (pdh - pdl),
                       2 * p - pdh, p - (pdh - pdl))  # fmt: skip


def opening_range(h: ArrayLike, lo: ArrayLike, bars: int) -> tuple[float, float] | None:
    """High and low of the first ``bars`` bars of the session (09:15–09:30 = three 5-minute bars)."""
    h, lo = _a(h), _a(lo)
    if h.size < bars:
        return None
    return float(h[:bars].max()), float(lo[:bars].min())


def rvol(today_cum_volume: float, past_cum_volume_same_time: ArrayLike) -> float | None:
    """Cumulative volume now ÷ the average cumulative volume at the same time on the last 20 days."""
    past = _a(past_cum_volume_same_time)
    past = past[~np.isnan(past)]
    if past.size == 0 or past.mean() <= 0:
        return None
    return float(today_cum_volume / past.mean())


def gap_pct(open_: float, prev_close: float) -> float:
    return (open_ / prev_close - 1) * 100


def rs_vs_index(stock_now: float, stock_open: float, index_now: float, index_open: float) -> float:
    """Stock % change minus Nifty % change since the open (Spec v2 §8.1)."""
    return (stock_now / stock_open - 1) * 100 - (index_now / index_open - 1) * 100


OI_STATES = {"long_buildup": 1.0, "short_covering": 0.5, "long_unwinding": -0.5, "short_buildup": -1.0}


def oi_buildup(price_change: float, oi_change: float) -> str | None:
    """Futures price and OI change since the previous close (Spec v2 §8.1)."""
    if price_change == 0 or oi_change == 0:
        return None
    if price_change > 0:
        return "long_buildup" if oi_change > 0 else "short_covering"
    return "short_buildup" if oi_change > 0 else "long_unwinding"
