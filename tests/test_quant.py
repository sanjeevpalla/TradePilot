"""Quant indicators and T (Spec v2 §8). RSI is checked against Wilder's worked example as published by
StockCharts; EMA, ATR and ADX against plain reference loops written from the textbook definitions."""

from __future__ import annotations

import math

import numpy as np
import pytest

from app.core.config import QuantConfig
from app.quant import indicators as ind
from app.quant.score import TechInputs, technical_score

# StockCharts "Relative Strength Index" worked example (Wilder smoothing). Its table seeds the averages with
# rounded values (0.24 / 0.10), so early values sit ~0.07 above the exact ones and converge by bar 32.
RSI_CLOSES = [
    44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28,
    46.28, 46.00, 46.03, 46.41, 46.22, 45.64, 46.21, 46.25, 45.71, 46.45, 45.78, 45.35, 44.03, 44.18,
    44.22, 44.57, 43.42, 42.66, 43.13,
]  # fmt: skip
RSI_EXPECTED = {14: 70.53, 15: 66.32, 16: 66.55, 17: 69.41, 18: 66.36, 19: 57.97, 20: 62.93, 32: 37.79}


def test_rsi_matches_wilder_example():
    r = ind.rsi(RSI_CLOSES, 14)
    assert np.isnan(r[:14]).all()
    for i, want in RSI_EXPECTED.items():
        assert r[i] == pytest.approx(want, abs=0.1), i  # well inside the ±0.5% release rule
    assert r[32] == pytest.approx(37.79, abs=0.005)


def test_ema_reference_loop():
    x = [10, 11, 12, 11, 13, 14, 13, 15]
    e = ind.ema(x, 3)
    ref, a = [10.0], 0.5
    for v in x[1:]:
        ref.append(a * v + (1 - a) * ref[-1])
    assert e == pytest.approx(ref)


def candles(n=60, seed=7):
    rng = np.random.default_rng(seed)
    c = 100 + np.cumsum(rng.normal(0, 0.5, n))
    o = np.concatenate(([100.0], c[:-1]))
    h = np.maximum(o, c) + rng.uniform(0, 0.4, n)
    lo = np.minimum(o, c) - rng.uniform(0, 0.4, n)
    v = rng.integers(1_000, 5_000, n).astype(float)
    return o, h, lo, c, v


def ref_tr(h, lo, c):
    rest = [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))]
    return [h[0] - lo[0], *rest]


def test_atr_is_wilder_smoothed_true_range():
    _, h, lo, c, _ = candles()
    a = ind.atr(h, lo, c, 14)
    tr = [h[0] - lo[0]] + [
        max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))
    ]
    ref = [math.nan] * 13 + [sum(tr[:14]) / 14]
    for i in range(14, len(tr)):
        ref.append((ref[-1] * 13 + tr[i]) / 14)
    assert np.isnan(a[:13]).all()
    assert a[13:] == pytest.approx(ref[13:])


def test_adx_reference_loop():
    _, h, lo, c, _ = candles(80)
    n = 14
    got = ind.adx(h, lo, c, n)

    def rma(xs):
        out = [math.nan] * (n - 1) + [sum(xs[:n]) / n]
        for x in xs[n:]:
            out.append((out[-1] * (n - 1) + x) / n)
        return out

    tr = [h[0] - lo[0]] + [
        max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, len(c))
    ]
    pdm, mdm = [0.0], [0.0]
    for i in range(1, len(c)):
        up, dn = h[i] - h[i - 1], lo[i - 1] - lo[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    atr_, p, m = rma(tr), rma(pdm), rma(mdm)
    dx = [abs(100 * p[i] / atr_[i] - 100 * m[i] / atr_[i]) / (100 * p[i] / atr_[i] + 100 * m[i] / atr_[i])
          for i in range(n - 1, len(c))]  # fmt: skip
    ref = rma(dx)
    assert got[2 * n - 2 :] == pytest.approx([100 * x for x in ref[n - 1 :]])
    assert np.isnan(got[: 2 * n - 2]).all()
    assert ((got[2 * n - 2 :] >= 0) & (got[2 * n - 2 :] <= 100)).all()


def test_vwap_session_anchored():
    h, lo, c, v = [10, 12], [8, 10], [9, 11], [100, 300]
    tp = [9, 11]
    assert ind.vwap(h, lo, c, v) == pytest.approx([9, (9 * 100 + 11 * 300) / 400])
    assert tp[0] == 9


def test_pivots_fractal_two_bars():
    h = [1, 2, 5, 2, 1, 3, 4, 3, 2]
    lo = [1, 0.5, 2, 0.4, 0.2, 1, 2, 1, 0.9]
    highs, lows = ind.pivots(h, lo, 2)
    assert highs == [2, 6] and lows == [4]


def test_daily_levels_classic_pivots_and_cpr():
    d = ind.daily_levels(110, 90, 105)
    p = 305 / 3
    assert d.pivot == pytest.approx(p)
    assert (d.bc, d.tc) == pytest.approx((100, 2 * p - 100))
    assert d.r1 == pytest.approx(2 * p - 90) and d.s1 == pytest.approx(2 * p - 110)
    assert d.r2 == pytest.approx(p + 20) and d.s2 == pytest.approx(p - 20)


def test_small_helpers():
    assert ind.opening_range([5, 7, 6, 9], [4, 5, 3, 8], 3) == (7, 3)
    assert ind.opening_range([5], [4], 3) is None
    assert ind.rvol(300, [100, 200, np.nan]) == pytest.approx(2.0)
    assert ind.rvol(300, []) is None
    assert ind.gap_pct(102, 100) == pytest.approx(2.0)
    assert ind.rs_vs_index(103, 100, 101, 100) == pytest.approx(2.0)
    assert ind.oi_buildup(1, 5) == "long_buildup"
    assert ind.oi_buildup(1, -5) == "short_covering"
    assert ind.oi_buildup(-1, 5) == "short_buildup"
    assert ind.oi_buildup(-1, -5) == "long_unwinding"
    assert ind.oi_buildup(0, 5) is None


W = QuantConfig().weights


def inputs(**kw) -> TechInputs:
    base = dict(price=101.0, session_open=100.0, vwap=100.5, atr=1.0, ema9=100.6, ema21=100.4, rsi=60.0,
                rvol=2.0, oi_state="long_buildup", rs_pct=0.75)  # fmt: skip
    return TechInputs(**(base | kw))


def test_t_components_follow_spec():
    s = technical_score(inputs(), W)
    assert s.components == {"vwap": 1.0, "ema": 0.2, "rsi": 0.4, "rvol": 0.5, "oi": 1.0, "rs": 0.5}
    assert s.t == pytest.approx(0.25 + 0.2 * 0.2 + 0.15 * 0.4 + 0.15 * 0.5 + 0.15 + 0.1 * 0.5)
    assert s.missing == []


def test_t_overextended_rsi_and_falling_price():
    s = technical_score(inputs(rsi=80, price=99.0, vwap=99.5, rs_pct=-3), W)
    assert s.components["rsi"] == 0.0  # overextended
    assert s.components["rvol"] == -0.5  # volume confirms the fall
    assert s.components["rs"] == -1.0  # clipped


def test_t_missing_inputs_score_zero():
    s = technical_score(inputs(oi_state=None, rvol=None, rs_pct=float("nan")), W)
    assert set(s.missing) == {"oi", "rvol", "rs"}
    assert s.components["oi"] == s.components["rvol"] == s.components["rs"] == 0.0
    assert -1 <= s.t <= 1


def test_weights_must_sum_to_one():
    with pytest.raises(ValueError):
        QuantConfig(weights={"vwap": 0.5, "ema": 0.2})
    assert sum(W.values()) == pytest.approx(1.0)


# --- Service core: point-in-time technicals on synthetic candles ------------------------------------------


def _day_bars(symbol, day, start_px, step, vol, oi=None):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.db.models import Candle

    t0 = datetime(day.year, day.month, day.day, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    out, px = [], start_px
    for i in range(75):
        o, c = px, px + step
        out.append(
            Candle(
                symbol=symbol,
                interval="5m",
                ts=t0 + timedelta(minutes=5 * i),
                o=o,
                h=max(o, c) + 0.2,
                l=min(o, c) - 0.2,
                c=c,
                volume=vol,
                oi=None if oi is None else oi + i,
                source="test",
            )
        )
        px = c
    return out


def test_compute_technicals_point_in_time():
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    from app.core.config import load_config
    from app.quant.service import compute
    from tests.conftest import ROOT

    cfg = load_config(ROOT / "config" / "tradepilot.yaml").config
    days = [date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)]
    hist = [b for d in days[:2] for b in _day_bars("INFY", d, 100, 0.01, 1000)]
    today = _day_bars("INFY", days[2], 101, 0.05, 2000)
    t = datetime(2026, 12, 11, 10, 15, 3, tzinfo=ZoneInfo("Asia/Kolkata"))
    closed = [b for b in today if b.ts <= datetime(2026, 12, 11, 10, 5, tzinfo=t.tzinfo)]  # closed by 10:10
    nifty = _day_bars("NIFTY", days[2], 24000, 1, 0)
    fut = _day_bars("INFYFUT", days[1], 100, 0.01, 0, oi=1000) + _day_bars("INFYFUT", days[2], 101, 0.05, 0,
                                                                            oi=2000)  # fmt: skip
    fut = [b for b in fut if b.ts <= closed[-1].ts]

    tech = compute("INFY", t, hist + closed, cfg, index_bars=nifty, future_bars=fut)
    assert tech is not None and tech.bar_ts == closed[-1].ts and len(closed) == 11
    assert tech.rvol == pytest.approx(2.0)  # twice the volume at the same time of day
    assert tech.price > tech.vwap and tech.ema9 > tech.ema21  # steady climb
    assert tech.oi_state == "long_buildup"  # futures up, OI up vs previous close
    assert tech.gap_pct == pytest.approx((101 / (100 + 75 * 0.01) - 1) * 100, abs=1e-3)
    assert tech.opening_range is not None and tech.levels is not None
    assert tech.score.t > 0.5 and tech.score.missing == []

    assert compute("INFY", t, hist, cfg) is None  # nothing closed today yet
