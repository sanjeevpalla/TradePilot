"""Market regime (HLD §5.3.3): risk_off, high_vol, trending or range, plus an ``event_day`` flag.

Recorded on every pipeline run and candidate so every backtest and weekly report can be broken down by
regime; in v1 it never changes the score. ``unknown`` means neither India VIX nor Nifty candles were
available to judge by.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig, RegimeConfig
from app.db.repos import intel as repo
from app.db.repos import market as market_repo
from app.intel.bias import geo_in_force
from app.quant import indicators as ind
from app.reaction.features import Bar

LABELS = ("risk_off", "high_vol", "trending", "range", "unknown")


@dataclass
class Regime:
    as_of: datetime
    label: str
    event_day: bool
    trend: str | None = None  # up / down when trending
    vix: float | None = None
    vix_change_pct: float | None = None
    vix_percentile: float | None = None  # where today's VIX sits in its last year, 0..100
    adx: float | None = None
    ema: float | None = None
    nifty: float | None = None
    bias_label: str | None = None
    reasons: list[str] = field(default_factory=list)
    event_reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Agg:
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: int


def resample(bars: Sequence[Bar], minutes: int, tz: ZoneInfo, open_: time) -> list[Agg]:
    """5-minute candles into ``minutes`` candles aligned to the session open (09:15, 09:30, ...).
    Only complete buckets are kept, except that a session's last bucket may be short at the close."""
    out: list[Agg] = []
    group: list[Bar] = []
    key = None
    per = minutes // 5

    def flush() -> None:
        if group:
            out.append(Agg(group[0].ts, group[0].o, max(b.h for b in group), min(b.l for b in group),
                           group[-1].c, sum(b.volume for b in group)))  # fmt: skip

    last_day = bars[-1].ts.astimezone(tz).date() if bars else None
    for b in bars:
        local = b.ts.astimezone(tz)
        mins = (local.hour * 60 + local.minute) - (open_.hour * 60 + open_.minute)
        k = (local.date(), mins // minutes)
        if k != key:
            flush()
            group, key = [], k
        group.append(b)
    if group and (len(group) == per or group[-1].ts.astimezone(tz).date() != last_day):
        flush()
    return out


def percentile_rank(history: Sequence[float], value: float) -> float:
    a = np.asarray(history, dtype=float)
    return float((a < value).mean() * 100) if len(a) else float("nan")


def classify(
    cfg: RegimeConfig,
    t: datetime,
    *,
    bias_label: str | None,
    vix: float | None,
    vix_change_pct: float | None,
    vix_history: Sequence[float],
    nifty15: Sequence[Agg],
    event_reasons: Sequence[str] = (),
) -> Regime:
    r = Regime(t, "range", bool(event_reasons), vix=vix, vix_change_pct=vix_change_pct, bias_label=bias_label,
               event_reasons=list(event_reasons))  # fmt: skip
    if vix is not None and len(vix_history) >= cfg.vix_min_days:
        r.vix_percentile = round(percentile_rank(vix_history[-cfg.vix_lookback_days :], vix), 1)
    elif vix is not None:
        r.notes.append(f"only {len(vix_history)} daily VIX closes: high_vol not judged")
    if len(nifty15) >= 2 * cfg.adx_period + 1:
        h = np.array([b.h for b in nifty15])
        lo = np.array([b.l for b in nifty15])
        c = np.array([b.c for b in nifty15])
        plus, minus, adx = ind.dmi(h, lo, c, cfg.adx_period)
        e = ind.ema(c, cfg.ema_period)
        r.adx, r.ema, r.nifty = round(float(adx[-1]), 2), round(float(e[-1]), 2), float(c[-1])
        up, down = plus[-1] > minus[-1] and c[-1] > e[-1], minus[-1] > plus[-1] and c[-1] < e[-1]
        if adx[-1] >= cfg.adx_trend and (up or down):
            r.trend = "up" if up else "down"
    else:
        r.notes.append(f"only {len(nifty15)} Nifty {cfg.bar_minutes}-minute candles: trend not judged")

    if bias_label == "risk_off":
        r.label, r.reasons = "risk_off", ["market bias is risk-off"]
    elif vix_change_pct is not None and vix_change_pct >= cfg.risk_off_vix_pct:
        r.label, r.reasons = "risk_off", [f"India VIX up {vix_change_pct:.1f}% on the day"]
    elif r.vix_percentile is not None and r.vix_percentile > cfg.high_vol_percentile:
        r.label = "high_vol"
        r.reasons = [f"India VIX {vix:.2f} at the {r.vix_percentile:.0f}th percentile of its last year"]
    elif r.trend is not None:
        r.label = "trending"
        side = "above" if r.trend == "up" else "below"
        r.reasons = [f"Nifty ADX {r.adx:.1f} ≥ {cfg.adx_trend:g}, price {side} EMA {cfg.ema_period}"]
    elif r.adx is None and r.vix_percentile is None:
        r.label = "unknown"
    else:
        r.label = "range"
    return r


async def regime_as_of(session: AsyncSession, cfg: AppConfig, t: datetime) -> Regime:
    """Point in time: candles closed by t, the bias run in force at t, macro headlines available by t."""
    rc = cfg.regime
    tz = ZoneInfo(cfg.timezone)
    delay = cfg.market_data.candle_available_delay_s
    today = t.astimezone(tz).date()
    day_start = datetime.combine(today, time.min, tz)
    bias = await repo.bias_as_of(session, today, t)
    bias_label = bias.label if bias else None

    # India VIX: Kite candles, else the Yahoo quote in macro_snapshot
    vix = vix_chg = None
    hist: list[float] = []
    bars = await market_repo.candles_as_of(session, "INDIAVIX", "5m", t, 1, delay)
    before_today = min(t, day_start + timedelta(seconds=delay + 1))
    daily = await market_repo.candles_as_of(
        session, "INDIAVIX", "1d", before_today, rc.vix_lookback_days, delay
    )
    if bars and bars[-1].ts >= day_start:
        vix = bars[-1].c
        if daily:
            vix_chg = (vix / daily[-1].c - 1) * 100
        hist = [d.c for d in daily]
    else:
        rows = await repo.macro_history(session, "INDIAVIX", t, rc.vix_lookback_days * 30)
        if rows:
            vix, vix_chg = rows[0].value, rows[0].change_pct
            per_day: dict = {}
            for r in rows:
                per_day.setdefault(r.ts.astimezone(tz).date(), r.value)  # latest quote of each day
            hist = [per_day[d] for d in sorted(per_day) if d < today]
        if daily and len(daily) > len(hist):
            hist = [d.c for d in daily]

    nifty = await market_repo.candles_as_of(session, "NIFTY", "5m", t, 75 * 6, delay)
    nifty15 = resample(nifty, rc.bar_minutes, tz, cfg.session.market_open)

    events: list[str] = []
    if today in rc.event_dates:
        events.append(f"scheduled: {rc.event_dates[today]}")
    if bias is not None and geo_in_force(bias.geo, bias.risk_off_reasons):  # the flag in force, not one grade
        events.append(f"major geopolitical event: {(bias.geo or {}).get('event', '')}".rstrip(": "))
    if rc.event_day_keywords:
        # since the previous evening: overnight policy and budget news counts for the next session
        heads = await repo.macro_headlines(session, day_start - timedelta(hours=9), t, 200)
        for *_, h in heads:
            low = h.casefold()
            hit = next((k for k in rc.event_day_keywords if k.casefold() in low), None)
            if hit:
                events.append(f"{hit}: {h[:120]}")
                if len(events) >= 5:
                    break
    return classify(rc, t, bias_label=bias_label, vix=vix, vix_change_pct=vix_chg, vix_history=hist,
                    nifty15=nifty15, event_reasons=events)  # fmt: skip


__all__ = ["LABELS", "Regime", "classify", "regime_as_of", "resample"]
