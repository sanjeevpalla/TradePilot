"""Quant agent read side (HLD §5.3): indicators and T for one stock at time t, point-in-time.

Only candles that had closed (plus the ingest delay) by ``t`` are used. EMA, RSI and ATR run over the
continuous 5-minute series across days, as on a TradingView chart; VWAP, the opening range, RVOL and the
relative strength restart at each session's open.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.models import Candle
from app.db.repos import market as market_repo
from app.quant import indicators as ind
from app.quant.score import TechInputs, TechScore, technical_score

BARS_PER_DAY = 75  # 09:15–15:30 in 5-minute bars
INDEX = "NIFTY"


@dataclass
class Technicals:
    symbol: str
    as_of: datetime
    bar_ts: datetime  # open time of the last closed 5-minute candle used
    price: float
    session_open: float
    vwap: float
    ema9: float
    ema21: float
    rsi: float
    atr: float
    rvol: float | None
    rs_pct: float | None
    gap_pct: float | None
    opening_range: tuple[float, float] | None
    oi_state: str | None
    levels: ind.DailyLevels | None
    swing_high: float | None
    swing_low: float | None
    score: TechScore
    notes: list[str] = field(default_factory=list)


def _local_day(ts: datetime, tz: ZoneInfo) -> date:
    return ts.astimezone(tz).date()


def _split_days(bars: Sequence[Candle], tz: ZoneInfo) -> dict[date, list[Candle]]:
    days: dict[date, list[Candle]] = {}
    for b in bars:
        days.setdefault(_local_day(b.ts, tz), []).append(b)
    return days


def compute(
    symbol: str,
    t: datetime,
    bars: Sequence[Candle],
    cfg: AppConfig,
    *,
    index_bars: Sequence[Candle] = (),
    future_bars: Sequence[Candle] = (),
) -> Technicals | None:
    """Pure core: ``bars`` are the stock's closed 5-minute candles up to t, oldest first."""
    q = cfg.quant
    tz = ZoneInfo(cfg.timezone)
    if not bars:
        return None
    today = _local_day(t, tz)
    days = _split_days(bars, tz)
    session = days.get(today)
    if not session:
        return None  # no candle closed yet today
    notes: list[str] = []
    h = np.array([b.h for b in bars])
    lo = np.array([b.l for b in bars])
    c = np.array([b.c for b in bars])
    e9, e21 = ind.ema(c, q.ema_fast)[-1], ind.ema(c, q.ema_slow)[-1]
    r = ind.rsi(c, q.rsi_period)[-1]
    a = ind.atr(h, lo, c, q.atr_period)[-1]
    if len(bars) < 2 * q.ema_slow:
        notes.append(f"only {len(bars)} candles: EMA / RSI / ATR still warming up")

    sh = np.array([b.h for b in session])
    sl = np.array([b.l for b in session])
    sc = np.array([b.c for b in session])
    sv = np.array([b.volume for b in session], dtype=float)
    vw = ind.vwap(sh, sl, sc, sv)[-1]
    price, s_open = float(sc[-1]), float(session[0].o)

    # RVOL: cumulative volume now vs the same time of day on the previous rvol_days sessions
    last_slot = session[-1].ts.astimezone(tz).time()
    past_days = sorted(d for d in days if d < today)[-q.rvol_days :]
    past_cum = [sum(b.volume for b in days[d] if b.ts.astimezone(tz).time() <= last_slot) for d in past_days]
    rv = ind.rvol(float(sv.sum()), past_cum) if past_cum else None
    if rv is None:
        notes.append("no volume history for RVOL")

    prev = days[past_days[-1]] if past_days else None
    levels = gap = None
    if prev:
        pdh, pdl, pdc = max(b.h for b in prev), min(b.l for b in prev), prev[-1].c
        levels = ind.daily_levels(pdh, pdl, pdc)
        gap = ind.gap_pct(s_open, pdc)

    rs = None
    idx_today = [b for b in index_bars if _local_day(b.ts, tz) == today and b.ts <= session[-1].ts]
    if idx_today:
        rs = ind.rs_vs_index(price, s_open, idx_today[-1].c, idx_today[0].o)
    else:
        notes.append("no Nifty candles for relative strength")

    oi_state = None
    if future_bars:
        fdays = _split_days(future_bars, tz)
        fprev = [d for d in fdays if d < today]
        last = fdays[today][-1] if today in fdays else None
        base = fdays[fprev[-1]][-1] if fprev else None
        if last is not None and base is not None and last.oi is not None and base.oi is not None:
            oi_state = ind.oi_buildup(last.c - base.c, (last.oi or 0) - (base.oi or 0))
    if oi_state is None:
        notes.append("no futures OI change")

    highs, lows = ind.pivots(h, lo, q.swing_bars)
    or_bars = ind.opening_range(sh, sl, q.opening_range_bars)

    score = technical_score(
        TechInputs(price, s_open, float(vw), float(a), float(e9), float(e21), float(r), rv, oi_state, rs),
        q.weights,
        q.rsi_overbought,
        q.rsi_oversold,
    )
    return Technicals(
        symbol=symbol,
        as_of=t,
        bar_ts=session[-1].ts,
        price=price,
        session_open=s_open,
        vwap=round(float(vw), 4),
        ema9=round(float(e9), 4),
        ema21=round(float(e21), 4),
        rsi=round(float(r), 2),
        atr=round(float(a), 4),
        rvol=round(rv, 3) if rv is not None else None,
        rs_pct=round(rs, 3) if rs is not None else None,
        gap_pct=round(gap, 3) if gap is not None else None,
        opening_range=or_bars if len(session) >= q.opening_range_bars else None,
        oi_state=oi_state,
        levels=levels,
        swing_high=float(h[highs[-1]]) if highs else None,
        swing_low=float(lo[lows[-1]]) if lows else None,
        score=score,
        notes=notes,
    )


@dataclass(frozen=True)
class TrendPoint:
    """The trend at one 5-minute close (entry modes): available from ``at``, the candle's close."""

    at: datetime
    close: float
    ema9: float
    ema21: float
    vwap: float


def trend_points(bars: Sequence[Candle], cfg: AppConfig, after: datetime) -> list[TrendPoint]:
    """EMA9 / EMA21 (over all ``bars``, as ``compute``) and the session VWAP at each of today's 5-minute
    closes after ``after``. ``bars``: closed 5-minute candles, oldest first; today is the last bar's day."""
    if not bars:
        return []
    tz = ZoneInfo(cfg.timezone)
    today = _local_day(bars[-1].ts, tz)
    c = np.array([b.c for b in bars])
    e9, e21 = ind.ema(c, cfg.quant.ema_fast), ind.ema(c, cfg.quant.ema_slow)
    first = next(i for i, b in enumerate(bars) if _local_day(b.ts, tz) == today)
    s = bars[first:]
    vw = ind.vwap(
        np.array([b.h for b in s]), np.array([b.l for b in s]), np.array([b.c for b in s]),
        np.array([b.volume for b in s], dtype=float),
    )  # fmt: skip
    out = []
    for j, b in enumerate(s):
        at = b.ts + timedelta(minutes=5)
        if at > after:
            i = first + j
            out.append(TrendPoint(at, float(b.c), float(e9[i]), float(e21[i]), float(vw[j])))
    return out


async def trend_as_of(
    session: AsyncSession, cfg: AppConfig, symbol: str, after: datetime, t: datetime
) -> list[TrendPoint]:
    """Point in time: the 5-minute closes usable by ``t``, after ``after``."""
    delay = cfg.market_data.candle_available_delay_s
    n = BARS_PER_DAY * (cfg.quant.rvol_days + 2)
    bars = await market_repo.candles_as_of(session, symbol, "5m", t, n, delay)
    return trend_points(bars, cfg, after)


async def technicals_as_of(
    session: AsyncSession, cfg: AppConfig, symbol: str, t: datetime
) -> Technicals | None:
    delay = cfg.market_data.candle_available_delay_s
    n = BARS_PER_DAY * (cfg.quant.rvol_days + 2)
    bars = await market_repo.candles_as_of(session, symbol, "5m", t, n, delay)
    index_bars = await market_repo.candles_as_of(session, INDEX, "5m", t, BARS_PER_DAY, delay)
    future_bars: list[Candle] = []
    tz = ZoneInfo(cfg.timezone)
    uni = await market_repo.universe_as_of(session, t.astimezone(tz).date())
    fut = next((u.future_symbol for u in uni if u.symbol == symbol), None)
    if fut:
        future_bars = await market_repo.candles_as_of(session, fut, "5m", t, 2 * BARS_PER_DAY, delay)
    return compute(symbol, t, bars, cfg, index_bars=index_bars, future_bars=future_bars)


__all__ = ["Technicals", "TrendPoint", "compute", "technicals_as_of", "trend_as_of", "trend_points"]
