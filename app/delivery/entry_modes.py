"""Entry modes (strategy.entry), pure. Long rules; Short is the mirror.

A card's entry can fill in several ways; each is a *variant*, ``mode[+guard][+confirm]``:

- ``fixed``: the zone set when the card is made (the tracker's own rule);
- ``tolerance``: the zone's top raised by ``tolerance_atr`` ATR. R is measured from the higher worst fill
  and the targets keep their R multiples;
- ``follow``: a pullback zone moves with the trend at each 5-minute close until it fills: its top goes to
  max(EMA9, VWAP), as when the card was made, and the stop and targets move with it, so R is unchanged.
  A breakout zone stays where it is.
- ``market``: no waiting for the zone: filled at the open of the first candle the trader can act on (from
  ``entry_from`` and ``tradable_from``), with the stop and targets moved with the fill, so R is unchanged.
  Priced in the shadow only (paper evidence for news-driven runners); never a live mode. Guard and
  confirm do not apply: there is no wait;
- ``+guard``: while the card waits, a 5-minute close below VWAP or below EMA21 means the trend broke and
  the card is ``cancelled``. Two stricter guards are priced in the shadow: ``+guardb`` needs the close
  ``guard_buffer_atr`` ATR beyond the line (a stock drifting on a flat VWAP does not cancel), ``+guard2``
  needs two such closes in a row;
- ``+confirm``: the 1-minute candle touching the zone fills only if it closes at or above the zone's top.

Until the fill, ``schedule`` gives the zone in force at each moment; from the fill on, the tracker runs the
card as usual (targets, trailing stop, forced exit). Live cards use ``strategy.entry``; every candidate is
also priced under each variant in ``strategy.entry.shadow`` (Metrics, entry modes).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from app.delivery.tracker import BAR, Levels, Track, track
from app.quant.service import TrendPoint
from app.reaction.features import Bar
from app.strategy.plan import tick_round

Segments = list[tuple[datetime | None, Levels]]  # (in force from, levels); the first from the start


GUARDS = ("guard", "guardb", "guard2")  # any close beyond / beyond by a buffer / two closes in a row


@dataclass(frozen=True)
class Variant:
    mode: str  # fixed / tolerance / follow / market
    guard: str = ""  # "" (none) or one of GUARDS
    confirm: bool = False

    @property
    def name(self) -> str:
        return self.mode + (f"+{self.guard}" if self.guard else "") + ("+confirm" if self.confirm else "")

    @property
    def plain(self) -> bool:
        """Exactly the tracker's own rule."""
        return self.mode == "fixed" and not self.guard and not self.confirm


def variant(name: str) -> Variant:
    mode, *flags = name.split("+")
    return Variant(mode, next((f for f in flags if f in GUARDS), ""), "confirm" in flags)


def _multiples(lv: Levels) -> list[float]:
    return [lv.direction * (t - lv.entry) / lv.r for t in lv.targets] if lv.r else []


def widen(lv: Levels, amount: float, tick: float) -> Levels:
    """The worst fill moved ``amount`` against the trade (top up for a Long); targets keep their R."""
    if amount <= 0:
        return lv
    d = lv.direction
    if d > 0:
        lv2 = replace(lv, entry_high=tick_round(lv.entry_high + amount, tick, "up"))
    else:
        lv2 = replace(lv, entry_low=tick_round(lv.entry_low - amount, tick, "down"))
    r = lv2.r
    return replace(lv2, targets=tuple(tick_round(lv2.entry + d * m * r, tick) for m in _multiples(lv)))


def shift(lv: Levels, delta: float) -> Levels:
    """Every level moved by ``delta`` (R unchanged)."""
    if delta == 0:
        return lv
    return replace(
        lv,
        entry_low=round(lv.entry_low + delta, 4),
        entry_high=round(lv.entry_high + delta, 4),
        sl=round(lv.sl + delta, 4),
        targets=tuple(round(t + delta, 4) for t in lv.targets),
    )


def broke(p: TrendPoint, direction: int, buffer: float = 0.0) -> bool:
    """The trend the trade needs is gone: a close on the wrong side of VWAP or EMA21 (by more than
    ``buffer``, in price)."""
    if direction > 0:
        return p.close < p.vwap - buffer or p.close < p.ema21 - buffer
    return p.close > p.vwap + buffer or p.close > p.ema21 + buffer


def schedule(
    lv: Levels,
    v: Variant,
    *,
    setup: str,
    trend: Sequence[TrendPoint],
    atr: float | None,
    tolerance_atr: float,
    tick: float = 0.05,
    guard_buffer_atr: float = 0.0,
) -> tuple[Segments, datetime | None]:
    """(the zone over time, when the trend guard cancels the card or None)."""
    d = lv.direction
    base = widen(lv, tolerance_atr * atr, tick) if v.mode == "tolerance" and atr else lv
    segs: Segments = [(None, base)]
    cancel = None
    end = min(lv.valid_until, lv.force_exit_at)
    buffer = guard_buffer_atr * atr if v.guard == "guardb" and atr else 0.0
    need = 2 if v.guard == "guard2" else 1  # broken closes in a row that cancel
    streak = 0
    for p in trend:
        if p.at >= end:
            break
        if v.guard:
            streak = streak + 1 if broke(p, d, buffer) else 0
            if streak >= need:
                cancel = p.at
                break
        if v.mode == "follow" and setup == "pullback":
            top = max(p.ema9, p.vwap) if d > 0 else min(p.ema9, p.vwap)
            top = tick_round(top, tick, "up" if d > 0 else "down")
            moved = shift(base, top - base.entry)
            if abs(moved.entry - segs[-1][1].entry) >= tick / 2:
                segs.append((p.at, moved))
    return segs, cancel


def active(segs: Segments, ts: datetime) -> Levels:
    """The levels in force at ``ts``."""
    cur = segs[0][1]
    for at, lv in segs[1:]:
        if at is not None and at <= ts:
            cur = lv
    return cur


def track_variant(
    lv: Levels,
    segs: Segments,
    cancel: datetime | None,
    bars: Sequence[Bar],
    now: datetime,
    *,
    confirm: bool = False,
) -> Track:
    """The card's lifecycle under a variant: the entry as the variant fills it, then the tracker's rules.
    ``lv`` carries the card's timing (entry_from, tradable_from, valid_until, force_exit_at)."""
    d = lv.direction
    end = min(lv.valid_until, lv.force_exit_at)
    if cancel is not None:
        end = min(end, cancel)
    touched_early = False

    def no_entry(at: datetime) -> Track:
        status = (
            "cancelled" if cancel is not None and at == cancel else "missed" if touched_early else "expired"
        )
        px = active(segs, at).entry
        return Track(status=status, events=[(at, status, px)], closed_at=at, exit_price=px, r_multiple=0.0)

    for i, b in enumerate(bars):
        if b.ts >= end:
            return no_entry(end)
        if lv.entry_from is not None and b.ts < lv.entry_from:
            continue
        z = active(segs, b.ts)
        in_zone = b.l <= z.entry_high and b.h >= z.entry_low
        if lv.tradable_from is not None and b.ts < lv.tradable_from:
            touched_early = touched_early or in_zone
            continue
        if in_zone and (not confirm or (b.c >= z.entry_high if d > 0 else b.c <= z.entry_low)):
            filled = replace(z, entry_from=b.ts, tradable_from=None, valid_until=b.ts + BAR,
                             force_exit_at=lv.force_exit_at)  # fmt: skip
            return track(filled, bars[i:], now)
    if now >= end:
        return no_entry(end)
    return Track()  # still waiting


def _market(lv: Levels, bars: Sequence[Bar], now: datetime, tick: float) -> tuple[Track, Levels]:
    end = min(lv.valid_until, lv.force_exit_at)
    for i, b in enumerate(bars):
        if b.ts >= end:
            break
        if (lv.entry_from is not None and b.ts < lv.entry_from) or (
            lv.tradable_from is not None and b.ts < lv.tradable_from
        ):
            continue
        fill = tick_round(b.o, tick, "up" if lv.direction > 0 else "down")
        moved = shift(lv, fill - lv.entry)
        filled = replace(moved, entry_from=b.ts, tradable_from=None, valid_until=b.ts + BAR,
                         force_exit_at=lv.force_exit_at)  # fmt: skip
        return track(filled, bars[i:], now), moved
    if now < end:
        return Track(), lv  # still waiting for the first tradable candle
    return Track(status="expired", events=[(end, "expired", lv.entry)], closed_at=end, exit_price=lv.entry,
                 r_multiple=0.0), lv  # fmt: skip


def run(
    lv: Levels,
    v: Variant,
    bars: Sequence[Bar],
    now: datetime,
    *,
    setup: str,
    trend: Sequence[TrendPoint],
    atr: float | None,
    tolerance_atr: float,
    tick: float = 0.05,
    guard_buffer_atr: float = 0.0,
) -> tuple[Track, Levels]:
    """(the variant's track, the levels it filled at, or those in force at ``now`` while it waits)."""
    if v.plain:
        return track(lv, bars, now), lv
    if v.mode == "market":
        return _market(lv, bars, now, tick)
    segs, cancel = schedule(lv, v, setup=setup, trend=trend, atr=atr, tolerance_atr=tolerance_atr, tick=tick,
                            guard_buffer_atr=guard_buffer_atr)  # fmt: skip
    tr = track_variant(lv, segs, cancel, bars, now, confirm=v.confirm)
    return tr, active(segs, tr.triggered_at or now)


__all__ = [
    "GUARDS",
    "Variant",
    "active",
    "broke",
    "run",
    "schedule",
    "shift",
    "track_variant",
    "variant",
    "widen",
]
