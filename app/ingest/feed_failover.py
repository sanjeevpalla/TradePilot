"""Kite -> Fyers failover of the live feed (HLD §11, decision 15).

``FeedArbiter`` decides, for each instant of the day, which feed owns the candles:

- Kite owns the day until it has had no ticks for ``failover_after_s`` in session (30 s to notice plus
  60 s to come back) and the Fyers backup is streaming; Fyers then owns from the next minute.
- Kite takes the day back once it has streamed for ``switch_back_after_s`` without a gap, at the next
  ``switch_back_boundary_min`` boundary (15 minutes: 1m, 5m and 15m candles all end there, so no candle
  is built from both feeds). A gap before that boundary cancels the hand-back.

A candle belongs to the feed that owns the instant it closes. Each feed writes through a ``GatedSink``,
so only the owner writes candles, publishes ``candle.closed`` events and LTP; both keep their own
status, and the arbiter publishes one combined status (``feed:kite``) that names the live source.

The backup streams at most ``backup_symbols`` instruments (Fyers Standard: 100): ``choose_backup`` takes
the indices, stocks with a live card, stocks with recent news (newest first), then their futures.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol

from app.core.clock import IST, Clock
from app.core.config import FyersConfig, MarketDataConfig
from app.ingest.candles import INTERVAL_MINUTES, Bar, floor_ts

log = logging.getLogger(__name__)

KITE, FYERS = "kite", "fyers"
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
_TICK = timedelta(microseconds=1)


def ceil_ts(t: datetime, minutes: int) -> datetime:
    f = floor_ts(t, minutes)
    return f if f == t else f + timedelta(minutes=minutes)


class StatusWriter(Protocol):
    async def set_feed_status(self, status: str, detail: str, source: str = KITE) -> None: ...


class FeedArbiter:
    def __init__(
        self, day: date, hours: tuple[time, time], fyers: FyersConfig, md: MarketDataConfig,
        writer: StatusWriter, clock: Clock,
    ):  # fmt: skip
        self.day = day
        self.hours = hours
        self.open = datetime.combine(day, hours[0], tzinfo=IST)
        self.close = datetime.combine(day, hours[1], tzinfo=IST)
        self.cfg = fyers
        self.no_tick_s = md.no_tick_alert_s
        self.grace_s = md.candle_close_grace_s
        self.clock = clock
        self._writer = writer
        self.switches: list[tuple[datetime, str]] = [(_EPOCH, KITE)]
        self.kite_last_tick: datetime | None = None
        self.kite_clean_since: datetime | None = None
        self.status: dict[str, tuple[str, str]] = {KITE: ("unknown", ""), FYERS: ("off", "")}
        self._published: tuple[str, str, str] | None = None

    # -- ownership ------------------------------------------------------------------------------------
    def owner_at(self, t: datetime) -> str:
        own = KITE
        for ts, src in self.switches:
            if ts > t:
                break
            own = src
        return own

    def owns(self, source: str, interval: str, start: datetime) -> bool:
        """Does ``source`` own the candle of ``interval`` starting at ``start`` (by when it closes)?"""
        minutes = INTERVAL_MINUTES.get(interval)
        if minutes is None:
            return source == KITE  # daily candles come from the EOD reconcile, never from the stream
        return self.owner_at(start + timedelta(minutes=minutes) - _TICK) == source

    # -- Kite health ----------------------------------------------------------------------------------
    def kite_tick(self, now: datetime) -> None:
        if self.kite_last_tick is None or (now - self.kite_last_tick).total_seconds() > self.no_tick_s:
            self.kite_clean_since = now
        self.kite_last_tick = now

    def in_session(self, now: datetime) -> bool:
        return self.open <= now <= self.close

    def kite_silent_s(self, now: datetime) -> float:
        """Seconds without a Kite tick in session (silence before the open counts from the open)."""
        if not self.in_session(now):
            return 0.0
        since = max(self.kite_last_tick or self.open, self.open)
        return (now - since).total_seconds()

    def _kite_gap(self, now: datetime) -> bool:
        return self.kite_last_tick is None or (now - self.kite_last_tick).total_seconds() > self.no_tick_s

    # -- decisions ------------------------------------------------------------------------------------
    def wants_fyers(self, now: datetime) -> bool:
        """Should the Fyers backup be connected now?"""
        if not self.cfg.backup_feed:
            return False
        last_ts, last_src = self.switches[-1]
        if last_src == FYERS:
            return now <= self.close + timedelta(minutes=2)
        if now < last_ts + timedelta(seconds=self.grace_s + 5):
            return True  # handing back: stay until the last Fyers candles before the switch are written
        return self.kite_silent_s(now) >= self.cfg.failover_after_s

    def fyers_ticking(self, now: datetime) -> None:
        """Fyers is streaming: take the feed over at the next minute if Kite is still silent."""
        last_ts, last_src = self.switches[-1]
        if last_src == FYERS or last_ts > now or self.kite_silent_s(now) < self.cfg.failover_after_s:
            return
        at = floor_ts(now, 1) + timedelta(minutes=1)
        self.switches.append((at, FYERS))
        log.error(
            "Kite live feed down: switching to the Fyers backup",
            extra={"alert": True, "notify": False, "at": at.astimezone(IST).strftime("%H:%M"),
                   "kite_silent_s": round(self.kite_silent_s(now))},
        )  # fmt: skip

    async def tick(self, now: datetime) -> None:
        """About once a second: hand the feed back to Kite (or cancel a hand-back), publish the status."""
        last_ts, last_src = self.switches[-1]
        if last_src == KITE and last_ts > now and self._kite_gap(now):
            self.switches.pop()
            log.warning("Kite dropped again before the hand-back; staying on the Fyers backup")
        elif last_src == FYERS and last_ts <= now and not self._kite_gap(now):
            assert self.kite_clean_since is not None
            if (now - self.kite_clean_since).total_seconds() >= self.cfg.switch_back_after_s:
                at = ceil_ts(now + _TICK, self.cfg.switch_back_boundary_min)
                self.switches.append((at, KITE))
                log.info(
                    "Kite live feed back: switching from the Fyers backup",
                    extra={"at": at.astimezone(IST).strftime("%H:%M")},
                )
        await self.publish(now)

    # -- status ---------------------------------------------------------------------------------------
    async def report(self, source: str, status: str, detail: str) -> None:
        self.status[source] = (status, detail)
        await self.publish(self.clock.now())

    async def publish(self, now: datetime) -> None:
        ks, kd = self.status[KITE]
        fs, fd = self.status[FYERS]
        if self.owner_at(now) == FYERS:
            out = (fs, "Fyers backup" + (f" ({fd})" if fd else "") + f"; Kite: {kd or ks}", FYERS)
        else:
            out = (ks, kd, KITE)
        if out != self._published:
            self._published = out
            await self._writer.set_feed_status(*out)


class CandleSinkLike(Protocol):
    async def write_bars(self, bars: list[Bar]) -> None: ...
    async def publish_closed(self, interval: str, ts: datetime, count: int) -> None: ...
    async def set_ltp(self, prices: dict[str, float]) -> None: ...
    async def set_spread(self, spreads: dict[str, float]) -> None: ...
    async def minute_bars(self, symbols: list[str], start: datetime, end: datetime) -> list[Bar]: ...


class GatedSink:
    """One feed's view of the shared sink: writes only what the arbiter says this feed owns."""

    def __init__(self, inner: CandleSinkLike, arbiter: FeedArbiter, source: str):
        self._inner = inner
        self._arb = arbiter
        self.source = source

    async def write_bars(self, bars: list[Bar]) -> None:
        mine = [b for b in bars if self._arb.owns(self.source, b.interval, b.ts)]
        if mine:
            await self._inner.write_bars(mine)

    async def publish_closed(self, interval: str, ts: datetime, count: int) -> None:
        if self._arb.owns(self.source, interval, ts):
            await self._inner.publish_closed(interval, ts, count)

    async def set_ltp(self, prices: dict[str, float]) -> None:
        if self._arb.owner_at(self._arb.clock.now()) == self.source:
            await self._inner.set_ltp(prices)

    async def set_spread(self, spreads: dict[str, float]) -> None:
        if self._arb.owner_at(self._arb.clock.now()) == self.source:
            await self._inner.set_spread(spreads)

    async def set_feed_status(self, status: str, detail: str) -> None:
        await self._arb.report(self.source, status, detail)

    async def minute_bars(self, symbols: list[str], start: datetime, end: datetime) -> list[Bar]:
        return await self._inner.minute_bars(symbols, start, end)


def choose_backup(
    indices: Sequence[str], focus: Iterable[str], futures: dict[str, str | None], limit: int
) -> list[str]:
    """What the backup streams, at most ``limit``: the indices, the ``focus`` stocks in order (live cards,
    then recent news, newest first; only universe stocks, the keys of ``futures``), then their futures."""
    out = list(dict.fromkeys(indices))[:limit]
    stocks = [s for s in dict.fromkeys(focus) if s in futures]
    for s in stocks:
        if len(out) >= limit:
            break
        out.append(s)
    for s in stocks:
        fut = futures.get(s)
        if len(out) >= limit:
            break
        if fut and s in out:
            out.append(fut)
    return out


__all__ = ["FYERS", "KITE", "FeedArbiter", "GatedSink", "ceil_ts", "choose_backup"]
