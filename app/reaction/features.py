"""Market reaction to one event for one ticker (HLD §5.3.2; Spec v2 §7.5), pure.

All prices come from closed candles available at ``t``. The base price is the close of the last 5-minute
candle that had closed when the news was first published. Returns are in ATR units so a 1% move means the
same for a sleepy and a jumpy stock: 5-minute ATR(14) at the base candle, and daily ATR(14) for the
multi-day drift and the opening gap. "Abnormal" means net of Nifty, or of the sector index when it has
candles.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

import numpy as np

from app.core.config import ReactionConfig
from app.quant import indicators as ind

STATES = ("priced_in", "confirming", "contradicting", "unreacted")
BAR = timedelta(minutes=5)


class Bar(Protocol):
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: int


@dataclass
class Reaction:
    symbol: str
    direction: int  # +1 / -1 / 0: the news direction for this ticker
    published_at: datetime
    as_of: datetime
    state: str  # priced_in / confirming / contradicting / unreacted
    late: bool  # Spec v2 §7.5: moved > priced_in_atr with the news since the first report
    active: bool  # younger than active_h (followed on every candle close)
    base_price: float | None = None
    price: float | None = None
    atr5: float | None = None
    atr_daily: float | None = None
    move_atr: float | None = None  # raw move since the first report, 5-min ATR
    pre_drift_5d_atr: float | None = None  # net of Nifty, daily ATR
    pre_drift_60m_atr: float | None = None  # net of Nifty, 5-min ATR
    abnormal_nifty_atr: float | None = None
    abnormal_sector_atr: float | None = None
    rvol: float | None = None
    gap_pct: float | None = None
    gap_atr_daily: float | None = None
    rs_sector_pct: float | None = None
    vwap_atr: float | None = None
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _close_at(bars: Sequence[Bar], ts: datetime) -> tuple[int, float] | None:
    """Index and close of the last bar that had closed by ``ts``."""
    idx = None
    for i, b in enumerate(bars):
        if b.ts + BAR <= ts:
            idx = i
        else:
            break
    return (idx, bars[idx].c) if idx is not None else None


def _ret(a: float, b: float) -> float:
    return b / a - 1


def in_session(ts: datetime, tz: ZoneInfo, open_: time, close: time, trading_day) -> bool:
    local = ts.astimezone(tz)
    return trading_day(local.date()) and open_ <= local.time() < close


def compute_reaction(
    symbol: str,
    direction: int,
    published_at: datetime,
    first_available_at: datetime,
    t: datetime,
    cfg: ReactionConfig,
    tz: ZoneInfo,
    *,
    bars: Sequence[Bar],
    index_bars: Sequence[Bar] = (),
    sector_bars: Sequence[Bar] = (),
    daily: Sequence[Bar] = (),
    index_daily: Sequence[Bar] = (),
    out_of_session: bool = False,
) -> Reaction:
    """``bars`` / ``index_bars`` / ``sector_bars``: closed 5-minute candles up to t, oldest first, covering
    the event and ``rvol_days`` sessions before it. ``daily`` / ``index_daily``: daily candles before the
    event day."""
    r = Reaction(symbol, direction, published_at, t, "unreacted", False,
                 active=(t - first_available_at).total_seconds() < cfg.active_h * 3600)  # fmt: skip
    base = _close_at(bars, published_at)
    if base is None or not bars or bars[-1].ts + BAR <= published_at:
        r.notes.append("no closed candle before and after the news yet")
        if base is None:
            return r
    bi, base_px = base
    h = np.array([b.h for b in bars])
    lo = np.array([b.l for b in bars])
    c = np.array([b.c for b in bars])
    atr5 = float(ind.atr(h, lo, c, 14)[bi])
    if not np.isfinite(atr5) or atr5 <= 0:
        r.notes.append("not enough candles for ATR")
        return r
    price = float(c[-1])
    r.base_price, r.price, r.atr5 = base_px, price, round(atr5, 4)
    r.move_atr = round((price - base_px) / atr5, 3)
    after = bars[-1].ts + BAR > published_at

    def abnormal(other: Sequence[Bar]) -> float | None:
        ob = _close_at(other, published_at)
        on = _close_at(other, bars[-1].ts + BAR)
        if ob is None or on is None:
            return None
        return round((_ret(base_px, price) - _ret(ob[1], on[1])) * base_px / atr5, 3)

    if after:
        r.abnormal_nifty_atr = abnormal(index_bars)
        r.abnormal_sector_atr = abnormal(sector_bars)
        if r.abnormal_nifty_atr is None:
            r.notes.append("no Nifty candles: abnormal return unknown")

    # last-hour drift before the news, net of Nifty
    p60 = _close_at(bars, published_at - timedelta(minutes=60))
    i60, ib = _close_at(index_bars, published_at - timedelta(minutes=60)), _close_at(index_bars, published_at)
    if p60 is not None and i60 is not None and ib is not None:
        r.pre_drift_60m_atr = round((_ret(p60[1], base_px) - _ret(i60[1], ib[1])) * base_px / atr5, 3)

    # multi-day drift before the news (daily ATR), net of Nifty
    if len(daily) > cfg.drift_days:
        dh = np.array([b.h for b in daily])
        dl = np.array([b.l for b in daily])
        dc = np.array([b.c for b in daily])
        atr_d = float(ind.atr(dh, dl, dc, 14)[-1]) if len(daily) >= 15 else float("nan")
        if np.isfinite(atr_d) and atr_d > 0:
            r.atr_daily = round(atr_d, 4)
            s0 = float(dc[-(cfg.drift_days + 1)])
            n0 = index_daily[-(cfg.drift_days + 1)].c if len(index_daily) > cfg.drift_days else None
            if n0 is not None and ib is not None:
                r.pre_drift_5d_atr = round((_ret(s0, base_px) - _ret(n0, ib[1])) * base_px / atr_d, 3)
    if r.atr_daily is None:
        r.notes.append("no daily candles for the 5-day drift")

    # opening gap of the first session after an out-of-session event
    if out_of_session:
        first = next((i for i, b in enumerate(bars) if b.ts >= published_at), None)
        if first is not None and first > 0:
            prev_close, open_ = bars[first - 1].c, bars[first].o
            r.gap_pct = round(ind.gap_pct(open_, prev_close), 3)
            if r.atr_daily:
                r.gap_atr_daily = round((open_ - prev_close) / r.atr_daily, 3)

    # today's session: RVOL since the news, RS vs sector, VWAP position
    today = bars[-1].ts.astimezone(tz).date()
    session = [b for b in bars if b.ts.astimezone(tz).date() == today]
    window = [b for b in session if b.ts + BAR > published_at]
    if window:
        first_slot, last_slot = window[0].ts.astimezone(tz).time(), window[-1].ts.astimezone(tz).time()
        days: dict = {}
        for b in bars:
            d = b.ts.astimezone(tz).date()
            if d < today and first_slot <= b.ts.astimezone(tz).time() <= last_slot:
                days[d] = days.get(d, 0) + b.volume
        past = [days[d] for d in sorted(days)[-cfg.rvol_days :]]
        rv = ind.rvol(float(sum(b.volume for b in window)), past) if past else None
        r.rvol = round(rv, 3) if rv is not None else None
    if r.rvol is None:
        r.notes.append("no volume history for RVOL")
    sec_today = [b for b in sector_bars if b.ts.astimezone(tz).date() == today and b.ts <= bars[-1].ts]
    if session and sec_today:
        r.rs_sector_pct = round(ind.rs_vs_index(price, session[0].o, sec_today[-1].c, sec_today[0].o), 3)
    if session:
        vw = ind.vwap([b.h for b in session], [b.l for b in session], [b.c for b in session],
                      [float(b.volume) for b in session])[-1]  # fmt: skip
        r.vwap_atr = round((price - float(vw)) / atr5, 3)

    r.state, r.reasons = classify(r, cfg)
    r.late = direction != 0 and r.move_atr is not None and direction * r.move_atr > cfg.priced_in_atr
    return r


def classify(r: Reaction, cfg: ReactionConfig) -> tuple[str, list[str]]:
    """The state for a positive event; mirrored for a negative one. Neutral news stays unreacted."""
    sign = r.direction
    if sign == 0:
        return "unreacted", ["neutral news"]
    why: list[str] = []
    if r.pre_drift_5d_atr is not None and sign * r.pre_drift_5d_atr >= cfg.pre_drift_daily_atr:
        why.append(f"{cfg.drift_days}-day drift {r.pre_drift_5d_atr:+.2f} daily ATR before the news")
    if r.pre_drift_60m_atr is not None and sign * r.pre_drift_60m_atr >= cfg.pre_drift_60m_atr:
        why.append(f"last-hour drift {r.pre_drift_60m_atr:+.2f} ATR before the news")
    if r.gap_atr_daily is not None and sign * r.gap_atr_daily >= cfg.gap_daily_atr:
        why.append(f"gap {r.gap_pct:+.2f}% ({r.gap_atr_daily:+.2f} daily ATR)")
    if why:
        return "priced_in", why
    abn = r.abnormal_sector_atr if r.abnormal_sector_atr is not None else r.abnormal_nifty_atr
    vs = "sector" if r.abnormal_sector_atr is not None else "Nifty"
    loud = r.rvol is not None and r.rvol >= cfg.rvol_min
    if abn is not None and loud:
        if sign * abn <= -cfg.contradict_atr:
            return "contradicting", [f"{abn:+.2f} ATR vs {vs} against the news, RVOL {r.rvol:.1f}"]
        if sign * abn >= cfg.confirm_atr:
            return "confirming", [f"{abn:+.2f} ATR vs {vs} with the news, RVOL {r.rvol:.1f}"]
    return "unreacted", []
