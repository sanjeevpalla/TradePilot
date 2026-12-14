"""Candles: tick -> 1-minute bars, and 1-minute -> 5 / 15-minute bars (HLD §5.1 "Market data").

The same resampling is used live and in backfill, so a 5-minute bar means the same thing in both.
Bar ``ts`` is the bar's open time (UTC). Daily bars use 00:00 IST of the trading date.

Volume comes from the exchange's cumulative day volume on each tick: a bar's volume is the cumulative
volume at its last tick minus the cumulative volume at the end of the previous bar. The first bar seen
for an instrument after (re)connecting missed earlier ticks and has no volume baseline, so it is
partial and not stored; the gap-fill from Kite historical (HLD §11) supplies it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta

from app.core.clock import IST

INTERVAL_MINUTES = {"1m": 1, "5m": 5, "15m": 15}
INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1d": 86_400}


@dataclass(frozen=True)
class Bar:
    symbol: str
    interval: str
    ts: datetime  # open time, UTC
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: int
    oi: int | None
    source: str

    def row(self) -> dict:
        return {
            "symbol": self.symbol,
            "interval": self.interval,
            "ts": self.ts,
            "o": self.o,
            "h": self.h,
            "l": self.l,
            "c": self.c,
            "volume": self.volume,
            "oi": self.oi,
            "source": self.source,
        }


def floor_ts(t: datetime, minutes: int) -> datetime:
    """Floor to a multiple of ``minutes`` since IST midnight (09:15 is on every 1/5/15 boundary)."""
    local = t.astimezone(IST)
    m = (local.hour * 60 + local.minute) // minutes * minutes
    return local.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0).astimezone(UTC)


def ist_midnight(d) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)


def resample(bars: Iterable[Bar], interval: str) -> list[Bar]:
    """Aggregate 1-minute bars (any symbols, any order) into ``interval`` bars."""
    minutes = INTERVAL_MINUTES[interval]
    groups: dict[tuple[str, datetime], list[Bar]] = {}
    for b in bars:
        groups.setdefault((b.symbol, floor_ts(b.ts, minutes)), []).append(b)
    out = []
    for (symbol, ts), g in groups.items():
        g.sort(key=lambda b: b.ts)
        out.append(
            Bar(
                symbol=symbol,
                interval=interval,
                ts=ts,
                o=g[0].o,
                h=max(b.h for b in g),
                l=min(b.l for b in g),
                c=g[-1].c,
                volume=sum(b.volume for b in g),
                oi=g[-1].oi,
                source=g[0].source,
            )
        )
    out.sort(key=lambda b: (b.ts, b.symbol))
    return out


def with_forming(stored: list[Bar], today_1m: list[Bar], interval: str, ltp: float | None,
                 now: datetime, session_close: time) -> list[Bar]:  # fmt: skip
    """The chart view of ``stored`` bars brought up to ``now`` (dashboard only, never stored).

    Higher bars that the stream has not written yet (the one forming, or a partial one left to the
    gap-fill) are built from today's 1-minute bars; the last bar of today then follows the live price
    (``ltp``). In session, a 1-minute chart also gets the minute that is forming. Bars added here carry the
    source ``live``.
    """
    out = list(stored)
    last = out[-1].ts if out else None
    if today_1m and interval != "1m":
        sym = today_1m[0].symbol
        if interval == "1d":
            day = ist_midnight(today_1m[0].ts.astimezone(IST).date())
            g = sorted(today_1m, key=lambda b: b.ts)
            fresh = [Bar(sym, "1d", day, g[0].o, max(b.h for b in g), min(b.l for b in g), g[-1].c,
                         sum(b.volume for b in g), g[-1].oi, "live")]  # fmt: skip
        else:
            fresh = [replace(b, source="live") for b in resample(today_1m, interval)]
        out += [b for b in fresh if last is None or b.ts > last]
    if not out or ltp is None:
        return out
    b = out[-1]
    local = now.astimezone(IST)
    if b.ts.astimezone(IST).date() != local.date() and interval != "1d":
        return out  # nothing today yet: the price is not this bar's
    if interval == "1d" and b.ts != ist_midnight(local.date()):
        return out
    if interval == "1m" and local.time() < session_close and floor_ts(now, 1) > b.ts:
        out.append(Bar(b.symbol, "1m", floor_ts(now, 1), ltp, ltp, ltp, ltp, 0, b.oi, "live"))
        return out
    out[-1] = replace(b, h=max(b.h, ltp), l=min(b.l, ltp), c=ltp)
    return out


@dataclass
class _Building:
    bar: Bar
    base_cum: int | None  # cumulative volume at the end of the previous bar
    last_cum: int | None
    partial: bool


class MinuteBarBuilder:
    """Builds 1-minute bars from ticks for many instruments, inside the session window only."""

    def __init__(self, session_open: time, session_close: time, source: str):
        self._open = session_open
        self._close = session_close
        self._source = source
        self._cur: dict[str, _Building] = {}
        self._last_cum: dict[str, int | None] = {}  # survives bar boundaries
        self._seen: set[str] = set()
        self.first_minute: dict[str, datetime] = {}  # first complete bar per symbol this connection

    def reset(self) -> None:
        """Call on reconnect: the next bar per symbol is partial (no baseline, missed ticks)."""
        self._cur.clear()
        self._last_cum.clear()
        self._seen.clear()
        self.first_minute.clear()

    def in_session(self, t: datetime) -> bool:
        return self._open <= t.astimezone(IST).time() < self._close

    def on_tick(
        self, symbol: str, ts: datetime, price: float, cum_volume: int | None, oi: int | None
    ) -> list[Bar]:
        """Add a tick. Returns bars this tick closed (complete ones only).

        A bar is complete only if this connection saw the instrument before the bar began; a tick before
        the session opens (pre-open) counts, so connecting before 09:15 gives a complete 09:15 bar.
        """
        if not self.in_session(ts):
            if ts.astimezone(IST).time() < self._open:
                self._seen.add(symbol)
                if cum_volume is not None:
                    self._last_cum[symbol] = cum_volume
            return []
        minute = floor_ts(ts, 1)
        closed: list[Bar] = []
        cur = self._cur.get(symbol)
        if cur is not None and minute < cur.bar.ts:
            return []  # late tick for a bar already closed
        if cur is not None and minute > cur.bar.ts:
            closed += self._finish(symbol)
            cur = None
        if cur is None:
            partial = symbol not in self._seen
            self._seen.add(symbol)
            if not partial:
                self.first_minute.setdefault(symbol, minute)
            prev_cum = self._last_cum.get(symbol)
            vol0 = 0 if prev_cum is None or cum_volume is None else max(0, cum_volume - prev_cum)
            self._cur[symbol] = _Building(
                bar=Bar(symbol, "1m", minute, price, price, price, price, vol0, oi, self._source),
                base_cum=prev_cum,
                last_cum=cum_volume,
                partial=partial,
            )
            if cum_volume is not None:
                self._last_cum[symbol] = cum_volume
            return closed
        b = cur.bar
        vol = b.volume
        if cum_volume is not None and cur.last_cum is not None:
            vol += max(0, cum_volume - cur.last_cum)
        cur.bar = replace(
            b, h=max(b.h, price), l=min(b.l, price), c=price, volume=vol, oi=oi if oi is not None else b.oi
        )
        if cum_volume is not None:
            cur.last_cum = cum_volume
            self._last_cum[symbol] = cum_volume
        return closed

    def _finish(self, symbol: str) -> list[Bar]:
        cur = self._cur.pop(symbol)
        return [] if cur.partial else [cur.bar]

    def close_due(self, now: datetime, grace_s: float) -> list[Bar]:
        """Close every bar whose minute ended at least ``grace_s`` ago (clock-driven close)."""
        cutoff = now - timedelta(seconds=grace_s)
        due = [s for s, c in self._cur.items() if c.bar.ts + timedelta(minutes=1) <= cutoff]
        out: list[Bar] = []
        for s in due:
            out += self._finish(s)
        return out


class Aggregator:
    """Rolls closed 1-minute bars into 5 / 15-minute bars as they arrive (live path).

    A higher bar is emitted only if the stream saw the instrument from the bar's start; otherwise it is
    partial (the stream joined mid-bar: start-up, reconnect) and is listed in ``partial`` so the caller can
    complete it from the stored 1-minute bars (the gap-fill stores the minutes before the join).
    """

    def __init__(self, intervals: tuple[str, ...] = ("5m", "15m")):
        self._intervals = intervals
        self._pending: dict[tuple[str, str, datetime], list[Bar]] = {}
        self.partial: list[tuple[str, str, datetime]] = []  # (interval, symbol, start) dropped as partial

    def add(self, bars: Iterable[Bar]) -> None:
        for b in bars:
            for iv in self._intervals:
                self._pending.setdefault((iv, b.symbol, floor_ts(b.ts, INTERVAL_MINUTES[iv])), []).append(b)

    def close_due(
        self, now: datetime, grace_s: float, first_minute: dict[str, datetime]
    ) -> dict[str, list[Bar]]:
        cutoff = now - timedelta(seconds=grace_s)
        out: dict[str, list[Bar]] = {iv: [] for iv in self._intervals}
        for key in [k for k in self._pending if k[2] + timedelta(minutes=INTERVAL_MINUTES[k[0]]) <= cutoff]:
            iv, symbol, start = key
            bars = self._pending.pop(key)
            seen_from = first_minute.get(symbol)
            if seen_from is None or seen_from > start:
                self.partial.append(key)  # stream joined mid-bar: completed from stored minutes
                continue
            out[iv] += resample(bars, iv)
        return out
