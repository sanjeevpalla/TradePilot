"""Alpha-decay study (HLD §10.0), pure: how much of an event's move is still there for a late entry.

For each stock event (researched cluster, stock, direction) published in session, from 1-minute candles:

- total move: from publication to the horizon (``horizon_min`` later, 15:15 at most), in the news direction,
  net of Nifty, in %;
- move left: the same from an entry at publication + each delay (30 s, 1, 2, 5, 15 min).

Per event type (and source tier) the study reports the mean of each and the share of the move left. An event
type with enough events whose share left at the trader's p75 total delay is under ``too_fast_share`` moves too
fast to be entered by hand: it is flagged for ``strategy.excluded_event_types`` (a config change the trader
makes; nothing is excluded automatically).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean
from typing import Protocol

MINUTE = timedelta(minutes=1)


class Bar(Protocol):
    ts: datetime
    o: float
    c: float


@dataclass(frozen=True)
class Event:
    event_type: str
    source_tier: str
    symbol: str
    direction: int
    published_at: datetime


def price_at(bars: Sequence[Bar], t: datetime) -> float | None:
    """Close of the last candle that had closed by ``t`` (point in time)."""
    ends = [b.ts + MINUTE for b in bars]
    i = bisect_right(ends, t)
    return bars[i - 1].c if i else None


def measure(ev: Event, bars: Sequence[Bar], nifty: Sequence[Bar], delays_s: Sequence[int],
            horizon: datetime) -> dict[int, tuple[float, float]] | None:  # fmt: skip
    """delay -> (move left %, total move %), or None when a price is missing."""
    t0 = ev.published_at
    p0, n0 = price_at(bars, t0), price_at(nifty, t0)
    ph, nh = price_at(bars, horizon), price_at(nifty, horizon)
    if None in (p0, n0, ph, nh):
        return None
    total = ev.direction * ((ph / p0 - 1) - (nh / n0 - 1)) * 100  # type: ignore[operator]
    out: dict[int, tuple[float, float]] = {}
    for d in delays_s:
        t = t0 + timedelta(seconds=d)
        pd, nd = price_at(bars, t), price_at(nifty, t)
        if pd is None or nd is None or t >= horizon:
            return None
        left = ev.direction * ((ph / pd - 1) - (nh / nd - 1)) * 100  # type: ignore[operator]
        out[d] = (left, total)
    return out


def aggregate(
    results: Sequence[tuple[Event, dict[int, tuple[float, float]]]], delays_s: Sequence[int]
) -> list[dict]:
    """Rows per (event type, tier) and (event type, all tiers) per delay."""
    groups: dict[tuple[str, str], list[dict[int, tuple[float, float]]]] = {}
    for ev, m in results:
        for key in ((ev.event_type, ev.source_tier), (ev.event_type, "*")):
            groups.setdefault(key, []).append(m)
    rows = []
    for (et, tier), ms in sorted(groups.items()):
        for d in delays_s:
            lefts = [m[d][0] for m in ms]
            totals = [m[d][1] for m in ms]
            ml, mt = mean(lefts), mean(totals)
            rows.append({
                "event_type": et, "source_tier": tier, "entry_delay_s": d, "n_events": len(ms),
                "mean_abnormal_pct": round(ml, 4), "mean_total_pct": round(mt, 4),
                "share_of_move_left": round(ml / mt, 4) if mt > 0 else None,
            })  # fmt: skip
    return rows


def p75(xs: Sequence[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(0.75 * (len(s) - 1))))]


def too_fast(rows: Sequence[dict], delay_s: float, min_events: int, share: float) -> list[dict]:
    """Event types (all tiers) with enough events whose share left at the delay is under ``share``.
    The delay is matched to the first studied delay at or after it (the last one if it is longer)."""
    delays = sorted({r["entry_delay_s"] for r in rows})
    if not delays:
        return []
    at = next((d for d in delays if d >= delay_s), delays[-1])
    out = []
    for r in rows:
        if r["source_tier"] != "*" or r["entry_delay_s"] != at or r["n_events"] < min_events:
            continue
        left = r["share_of_move_left"]
        if r["mean_total_pct"] <= 0:
            continue  # no move to capture at all: not a speed problem
        if left is None or left < share:
            out.append({"event_type": r["event_type"], "n_events": r["n_events"], "delay_s": at,
                        "share_of_move_left": left, "mean_total_pct": r["mean_total_pct"]})  # fmt: skip
    return out


__all__ = ["Event", "aggregate", "measure", "p75", "price_at", "too_fast"]
