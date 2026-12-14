"""Indicators against TradingView's Pine definitions (``tests/pine_ref.py``), bar by bar, on random candles:
trending, choppy, with flat bars and gaps. The release rule is ±0.5% of TradingView (Spec v2 §8.1); the port
is exact, so the tolerance here is 1e-9."""

from __future__ import annotations

import numpy as np
import pytest

from app.quant import indicators as ind
from tests import pine_ref as pine


def series(seed: int, n: int = 300, flat_every: int = 0):
    rng = np.random.default_rng(seed)
    drift = rng.choice([-0.05, 0.0, 0.08])
    c = 500 + np.cumsum(rng.normal(drift, 1.5, n))
    o = np.concatenate(([500.0], c[:-1])) + rng.normal(0, 0.6, n)  # opening gaps
    h = np.maximum(o, c) + rng.uniform(0, 1.2, n)
    lo = np.minimum(o, c) - rng.uniform(0, 1.2, n)
    if flat_every:
        for i in range(5, n, flat_every):  # a bar with no range at the previous close
            o[i] = h[i] = lo[i] = c[i] = c[i - 1]
    v = rng.integers(500, 50_000, n).astype(float)
    return o.tolist(), h.tolist(), lo.tolist(), c.tolist(), v.tolist()


def same(got, want):
    got = np.asarray(got, dtype=float)
    want = np.array([np.nan if w is None else w for w in want], dtype=float)
    assert np.array_equal(np.isnan(got), np.isnan(want)), "defined on different bars"
    ok = ~np.isnan(want)
    assert got[ok] == pytest.approx(want[ok], rel=1e-9, abs=1e-9)


CASES = [(seed, flat) for seed in (1, 2, 3, 4) for flat in (0, 17)]


@pytest.mark.parametrize(("seed", "flat"), CASES)
def test_ema_rma_atr_rsi(seed, flat):
    _, h, lo, c, _ = series(seed, flat_every=flat)
    for n in (9, 14, 21):
        same(ind.ema(c, n), pine.ema(c, n))
        same(ind.rma(c, n), pine.rma(c, n))
    same(ind.atr(h, lo, c, 14), pine.atr(h, lo, c, 14))
    same(ind.rsi(c, 14), pine.rsi(c, 14))


@pytest.mark.parametrize(("seed", "flat"), CASES)
def test_dmi_adx(seed, flat):
    _, h, lo, c, _ = series(seed, flat_every=flat)
    plus, minus, adx = ind.dmi(h, lo, c, 14)
    rp, rm, ra = pine.dmi(h, lo, c, 14, 14)
    same(plus, rp)
    same(minus, rm)
    same(adx, ra)


def test_vwap():
    _, h, lo, c, v = series(9, 75)
    same(ind.vwap(h, lo, c, v), pine.vwap(h, lo, c, v))


def test_rma_reseeds_after_a_gap_like_pine():
    x = [1.0, 2, 3, 4, None, 5, 6, 7, 8, 9]
    got = ind.rma([np.nan if v is None else v for v in x], 3)
    same(got, pine.rma(x, 3))
    assert np.isnan(got[4:7]).all() and got[7] == pytest.approx(6.0)
