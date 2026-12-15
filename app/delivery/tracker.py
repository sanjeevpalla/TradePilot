"""Card lifecycle (HLD §7.3), pure: New → Triggered → TP1 → TP2 → ... → Target, or a stop on the way.

Run over closed 1-minute candles from the card's approval. An equal part of the position is booked at each
target (TP1 at 2R, then every 0.5R: ``strategy.plan``) and the stop trails one step behind: to entry
after TP1, to the previous target after each next one. Final states:

- ``sl``: stopped before TP1 (-1R);
- ``break_even``: back to entry after TP1;
- ``trail_stop``: back to the previous target after TP2 or later;
- ``target``: the last target reached;
- ``expired``: the entry zone not reached in time (no trade);
- ``missed``: the entry zone was touched only before the trader could act (no trade, HLD §10.0);
- ``cancelled``: still waiting when the day's last allowed trade filled (``strategy.max_taken`` with
  ``card_limit: taken``), or no capital left in the pool when its entry filled: no trade (``daily_cutoff``,
  ``fit_qty``, applied by ``tracking.track_cards``);
- ``force_exit``: still open at 15:15, closed at that minute's open.

Entry opens at ``entry_from`` (the close of the 5-minute candle in progress at the card,
``strategy.plan.entry_after_candle_min``): earlier candles are not looked at at all, so a spike right after
the card neither fills it nor counts as a touch.

Realistic fills (HLD §10.0): with ``tradable_from`` set (sent time plus the trader's p75 delay), only
candles that start at or after it can fill the entry; earlier candles are watched for a touch of the zone
only, which turns a later expiry into ``missed``.

Within one candle the order of high and low is unknown, so the stop is assumed to come first
(conservative). R uses the worst fill in the entry zone. The same function prices vetoed candidates and
the baselines as if they had been issued (HLD §10.2).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.reaction.features import Bar

FINAL = ("target", "sl", "break_even", "trail_stop", "expired", "missed", "cancelled", "force_exit")
NO_ENTRY = ("expired", "missed", "cancelled")
TP_STATUSES = tuple(f"tp{i}" for i in range(1, 10))
BAR = timedelta(minutes=1)


@dataclass(frozen=True)
class Levels:
    direction: int
    entry_low: float
    entry_high: float
    sl: float
    targets: tuple[float, ...]
    valid_until: datetime
    force_exit_at: datetime
    tradable_from: datetime | None = None  # first moment the trader can be in (None: from the first candle)
    entry_from: datetime | None = None  # the plan's entry opening: candles before it are ignored (None: none)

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
    targets_hit: int = 0

    @property
    def final(self) -> bool:
        return self.status in FINAL

    @property
    def exit_orders(self) -> int:
        """Orders to get out: one per target booked, plus one for what was left (if anything)."""
        if self.status in NO_ENTRY or self.triggered_at is None:
            return 0
        return self.targets_hit + (0 if self.status == "target" else 1)


def track(lv: Levels, bars: Sequence[Bar], now: datetime) -> Track:
    """``bars``: closed 1-minute candles from the approval time to ``now``, oldest first."""
    d = lv.direction
    n = len(lv.targets)
    part = 1.0 / n
    tr = Track()
    stop = lv.sl
    booked = 0.0  # R already booked at targets
    touched_early = False  # the zone was reached before the trader could act
    last = min(lv.valid_until, lv.force_exit_at)

    def no_entry(ts: datetime) -> None:
        close(ts, "missed" if touched_early else "expired", lv.entry)

    def move(px: float) -> float:
        return d * (px - lv.entry) / lv.r

    def go(ts: datetime, status: str, px: float) -> None:
        tr.status = status
        tr.events.append((ts, status, px))

    def close(ts: datetime, status: str, px: float) -> None:
        go(ts, status, px)
        tr.closed_at, tr.exit_price = ts, px
        rest = 1.0 - tr.targets_hit * part
        tr.r_multiple = 0.0 if status in NO_ENTRY else round(booked + rest * move(px), 3)

    for b in bars:
        end = b.ts + BAR
        if tr.status == "new":
            if b.ts >= last:
                no_entry(last)
                break
            if lv.entry_from is not None and b.ts < lv.entry_from:
                continue
            in_zone = b.l <= lv.entry_high and b.h >= lv.entry_low
            if lv.tradable_from is not None and b.ts < lv.tradable_from:
                touched_early = touched_early or in_zone
                continue
            if in_zone:
                tr.triggered_at = b.ts
                go(b.ts, "triggered", lv.entry)
            else:
                continue
        if b.ts >= lv.force_exit_at:
            close(lv.force_exit_at, "force_exit", b.o)
            break
        if (b.l <= stop) if d > 0 else (b.h >= stop):
            k = tr.targets_hit
            close(end, "sl" if k == 0 else "break_even" if k == 1 else "trail_stop", stop)
            break
        while tr.targets_hit < n:
            tp = lv.targets[tr.targets_hit]
            if not ((b.h >= tp) if d > 0 else (b.l <= tp)):
                break
            tr.targets_hit += 1
            booked += part * move(tp)
            stop = lv.entry if tr.targets_hit == 1 else lv.targets[tr.targets_hit - 2]
            go(end, f"tp{tr.targets_hit}", tp)
        if tr.targets_hit == n:
            close(end, "target", lv.targets[-1])
            break
    else:
        if tr.status == "new" and now >= last:
            no_entry(last)
        elif tr.triggered_at is not None and not tr.final and now >= lv.force_exit_at and bars:
            close(lv.force_exit_at, "force_exit", bars[-1].c)
    return tr


@dataclass(frozen=True)
class Cutoff:
    at: datetime  # when the day's last allowed trade filled
    allowed: frozenset[int]  # the cards whose entries are the day's trades


def daily_cutoff(entries: dict[int, datetime], max_taken: int) -> Cutoff | None:
    """The day's trades are its first ``max_taken`` entries (card id -> entry time; ties by card id, the
    earlier card first). None while fewer have filled."""
    order = sorted(entries.items(), key=lambda kv: (kv[1], kv[0]))
    if max_taken < 1 or len(order) < max_taken:
        return None
    return Cutoff(order[max_taken - 1][1], frozenset(cid for cid, _ in order[:max_taken]))


def apply_cutoff(lv: Levels, tr: Track, cut: Cutoff | None, card_id: int, approved_at: datetime) -> Track:
    """``tr`` unless the card was still waiting at the cut-off (not entered before it, not closed before
    it): then ``cancelled`` at the cut-off, no trade."""
    if cut is None or card_id in cut.allowed:
        return tr
    if tr.triggered_at is not None and tr.triggered_at < cut.at:
        return tr  # entered before the limit was reached (and not by a taken trade: the trader's call)
    if tr.final and tr.closed_at is not None and tr.closed_at <= cut.at:
        return tr  # expired or missed before
    return cancelled(lv, max(cut.at, approved_at))


def cancelled(lv: Levels, at: datetime) -> Track:
    """No trade: closed as ``cancelled`` at ``at`` (trade limit filled, or no capital left at the fill)."""
    out = Track(status="cancelled", events=[(at, "cancelled", lv.entry)], closed_at=at, exit_price=lv.entry)
    out.r_multiple = 0.0
    return out


def fit_qty(qty: int, free: float, entry: float) -> int:
    """The card's quantity, cut to the capital pool left at the fill (``free``, Rs of position value)."""
    return max(0, min(qty, math.floor(max(free, 0.0) / entry))) if entry > 0 else 0
