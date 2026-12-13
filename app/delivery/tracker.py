"""Card lifecycle (HLD §7.3), pure: New → Triggered → TP1 → TP2 / BreakEven, or SL, Expired, ForceExit.

Run over closed 1-minute candles from the card's approval. Within one candle the order of high and low
is unknown, so the stop is assumed to come first (conservative). The theoretical result in R uses the
worst fill in the entry zone, books ``tp1_fraction`` of the position at TP1 and moves the stop to entry
for the rest (Spec v2 §9.3). The same function prices vetoed candidates as if they had been issued, for
the veto counterfactuals (HLD §10.2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.reaction.features import Bar

FINAL = ("tp2", "sl", "break_even", "expired", "force_exit")
BAR = timedelta(minutes=1)


@dataclass(frozen=True)
class Levels:
    direction: int
    entry_low: float
    entry_high: float
    sl: float
    tp1: float
    tp2: float
    valid_until: datetime
    force_exit_at: datetime

    @property
    def entry(self) -> float:
        """The worst fill: the top of the zone for a Long, the bottom for a Short."""
        return self.entry_high if self.direction > 0 else self.entry_low

    @property
    def r(self) -> float:
        return abs(self.entry - self.sl)


@dataclass
class Track:
    status: str = "new"
    events: list[tuple[datetime, str, float]] = field(default_factory=list)  # (time, status, price)
    triggered_at: datetime | None = None
    closed_at: datetime | None = None
    exit_price: float | None = None
    r_multiple: float | None = None  # theoretical, when final

    @property
    def final(self) -> bool:
        return self.status in FINAL


def track(lv: Levels, bars: Sequence[Bar], now: datetime, tp1_fraction: float = 0.5) -> Track:
    """``bars``: closed 1-minute candles from the approval time to ``now``, oldest first."""
    d = lv.direction
    tr = Track()
    stop = lv.sl
    booked = 0.0  # R already booked at TP1

    def move(px: float) -> float:
        return d * (px - lv.entry) / lv.r

    def go(ts: datetime, status: str, px: float) -> None:
        tr.status = status
        tr.events.append((ts, status, px))

    def close(ts: datetime, status: str, px: float) -> None:
        go(ts, status, px)
        tr.closed_at, tr.exit_price = ts, px
        rest = 1 - tp1_fraction if booked else 1.0
        tr.r_multiple = round(booked + rest * move(px), 3) if status != "expired" else 0.0

    for b in bars:
        end = b.ts + BAR
        if tr.status == "new":
            if b.ts >= lv.valid_until:
                close(lv.valid_until, "expired", lv.entry)
                break
            if b.ts >= lv.force_exit_at:
                close(lv.force_exit_at, "expired", lv.entry)
                break
            if b.l <= lv.entry_high and b.h >= lv.entry_low:
                tr.triggered_at = b.ts
                go(b.ts, "triggered", lv.entry)
            else:
                continue
        if b.ts >= lv.force_exit_at:
            close(lv.force_exit_at, "force_exit", b.o)
            break
        lo_hit = b.l <= stop if d > 0 else b.h >= stop
        if lo_hit:
            if tr.status == "tp1":
                close(end, "break_even", stop)
            else:
                close(end, "sl", stop)
            break
        hit1 = b.h >= lv.tp1 if d > 0 else b.l <= lv.tp1
        hit2 = b.h >= lv.tp2 if d > 0 else b.l <= lv.tp2
        if tr.status == "triggered" and hit1:
            go(end, "tp1", lv.tp1)
            booked = tp1_fraction * move(lv.tp1)
            stop = lv.entry  # SL to entry after TP1
        if tr.status == "tp1" and hit2:
            close(end, "tp2", lv.tp2)
            break
    else:
        if tr.status == "new" and now >= min(lv.valid_until, lv.force_exit_at):
            close(min(lv.valid_until, lv.force_exit_at), "expired", lv.entry)
        elif tr.status in ("triggered", "tp1") and now >= lv.force_exit_at and bars:
            close(lv.force_exit_at, "force_exit", bars[-1].c)
    return tr
