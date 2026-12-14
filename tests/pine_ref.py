"""TradingView Pine definitions, ported bar by bar from the Pine v5 reference manual (``ta.*`` "pine_*"
equivalents), with ``na`` as None. Slow and literal on purpose: the tests hold ``app.quant.indicators`` to
these, so the dashboard's values match TradingView's on the same candles (Spec v2 §8.1, HLD §10)."""

from __future__ import annotations

from collections.abc import Sequence

Na = float | None


def _na(x: Na) -> bool:
    return x is None or x != x


def nz(x: Na, y: float = 0.0) -> float:
    return y if _na(x) else x  # type: ignore[return-value]


def sma(src: Sequence[Na], length: int) -> list[Na]:
    out: list[Na] = []
    for i in range(len(src)):
        win = src[max(0, i - length + 1) : i + 1]
        out.append(None if i < length - 1 or any(_na(v) for v in win) else sum(win) / length)  # type: ignore[arg-type]
    return out


def rma(src: Sequence[Na], length: int) -> list[Na]:
    """sum := na(sum[1]) ? ta.sma(src, length) : alpha * src + (1 - alpha) * nz(sum[1])"""
    alpha, seed, out = 1 / length, sma(src, length), []
    for i, x in enumerate(src):
        prev = out[i - 1] if i else None
        if _na(prev):
            out.append(seed[i])
        else:
            out.append(None if _na(x) else alpha * x + (1 - alpha) * nz(prev))  # type: ignore[operator]
    return out


def ema(src: Sequence[Na], length: int) -> list[Na]:
    """sum := na(sum[1]) ? src : alpha * src + (1 - alpha) * nz(sum[1])"""
    alpha, out = 2 / (length + 1), []
    for i, x in enumerate(src):
        prev = out[i - 1] if i else None
        out.append(x if _na(prev) else (None if _na(x) else alpha * x + (1 - alpha) * nz(prev)))  # type: ignore[operator]
    return out


def tr(h, lo, c, handle_na: bool) -> list[Na]:
    out: list[Na] = []
    for i in range(len(c)):
        if i == 0:
            out.append(h[0] - lo[0] if handle_na else None)
        else:
            out.append(max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])))
    return out


def atr(h, lo, c, length: int) -> list[Na]:
    return rma(tr(h, lo, c, True), length)


def rsi(x, length: int) -> list[Na]:
    """u = max(x - x[1], 0); d = max(x[1] - x, 0); rs = rma(u) / rma(d); 100 - 100 / (1 + rs)"""
    u = [None] + [max(x[i] - x[i - 1], 0.0) for i in range(1, len(x))]
    d = [None] + [max(x[i - 1] - x[i], 0.0) for i in range(1, len(x))]
    ru, rd = rma(u, length), rma(d, length)
    out: list[Na] = []
    for a, b in zip(ru, rd, strict=True):
        if _na(a) or _na(b):
            out.append(None)
        elif b == 0:
            out.append(100.0)
        else:
            out.append(100 - 100 / (1 + a / b))  # type: ignore[operator]
    return out


def dmi(h, lo, c, length: int, adx_len: int) -> tuple[list[Na], list[Na], list[Na]]:
    up = [None] + [h[i] - h[i - 1] for i in range(1, len(h))]
    down = [None] + [-(lo[i] - lo[i - 1]) for i in range(1, len(lo))]
    pdm = [None if _na(u) else (u if u > d and u > 0 else 0.0) for u, d in zip(up, down, strict=True)]
    mdm = [None if _na(d) else (d if d > u and d > 0 else 0.0) for u, d in zip(up, down, strict=True)]
    trur = rma(tr(h, lo, c, False), length)

    def fixnan(xs: list[Na]) -> list[Na]:
        out: list[Na] = []
        for x in xs:
            out.append(out[-1] if _na(x) and out else x)
        return out

    def di(dm: list[Na]) -> list[Na]:
        sm = rma(dm, length)
        return fixnan(
            [None if _na(a) or _na(t) or t == 0 else 100 * a / t for a, t in zip(sm, trur, strict=True)]
        )  # type: ignore[operator]

    plus, minus = di(pdm), di(mdm)
    dx: list[Na] = []
    for p, m in zip(plus, minus, strict=True):
        if _na(p) or _na(m):
            dx.append(None)
        else:
            s = p + m  # type: ignore[operator]
            dx.append(abs(p - m) / (1 if s == 0 else s))  # type: ignore[operator]
    adx = [None if _na(v) else 100 * v for v in rma(dx, adx_len)]  # type: ignore[operator]
    return plus, minus, adx


def vwap(h, lo, c, v) -> list[float]:
    """ta.vwap(hlc3), anchored at the session start (one session's bars)."""
    out, pv, vv = [], 0.0, 0.0
    for i in range(len(c)):
        tp = (h[i] + lo[i] + c[i]) / 3
        pv, vv = pv + tp * v[i], vv + v[i]
        out.append(pv / vv if vv > 0 else tp)
    return out
