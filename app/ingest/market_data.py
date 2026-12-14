"""Live market data: Kite ticks -> candles, LTP and events (HLD §5.1, §7.2, §8.3, §11).

Pieces:
- ``MarketDataService``: pure state machine fed with ticks and clock ticks; emits candles to a sink.
- ``RedisDbSink``: writes candles to Postgres, LTP to Redis, and ``candle.closed`` events.
- ``run_market_data``: supervisor. Connects only on trading days inside the stream window and only with
  a valid Kite session; reconnects with backoff; gap-fills missed candles from Kite historical.
- ``eod_reconcile``: after the close, replaces the day's live-built candles with Kite historical ones
  (exchange-built) and stores the daily candle.
- ``refresh_reference``: instrument master and the day's F&O universe.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Protocol

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST, Clock
from app.core.config import AppConfig
from app.db.repos import market as market_repo
from app.ingest.calendar import TradingCalendar
from app.ingest.candles import (
    INTERVAL_MINUTES,
    Aggregator,
    Bar,
    MinuteBarBuilder,
    floor_ts,
    ist_midnight,
    resample,
)
from app.ingest.fyers import parse_symbol_master
from app.ingest.http_policy import backoff_delay
from app.ingest.kite import KiteError, KiteRest, KiteTokenError
from app.ingest.kite_stream import KiteAuthError, Tick, stream_ticks
from app.ingest.option_repair import repair_option_chain
from app.ingest.reference import build_reference
from app.ingest.sessions import SessionStore

log = logging.getLogger(__name__)

CANDLE_STREAM = "candle.closed"
LTP_TTL_S = 18 * 3600


@dataclass(frozen=True)
class StreamInstrument:
    symbol: str
    token: int
    kind: str  # EQ / FUT / INDEX


class CandleSink(Protocol):
    async def write_bars(self, bars: list[Bar]) -> None: ...
    async def publish_closed(self, interval: str, ts: datetime, count: int) -> None: ...
    async def set_ltp(self, prices: dict[str, float]) -> None: ...
    async def set_feed_status(self, status: str, detail: str) -> None: ...


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=IST)


class MarketDataService:
    def __init__(
        self, instruments: list[StreamInstrument], cfg: AppConfig, sink: CandleSink, source: str = "kite"
    ):
        self.by_token = {i.token: i for i in instruments}
        self.cfg = cfg
        self.md = cfg.market_data
        self.sink = sink
        self.builder = MinuteBarBuilder(cfg.session.market_open, cfg.session.market_close, source)
        self.agg = Aggregator()
        self._ltp: dict[str, float] = {}
        self._last_ltp_flush: datetime | None = None
        self.last_tick_at: datetime | None = None
        self.feed_up: bool | None = None
        self._pending: list[Bar] = []

    def on_ticks(self, ticks: list[Tick], now: datetime) -> None:
        self.last_tick_at = now
        for t in ticks:
            inst = self.by_token.get(t.token)
            if inst is None:
                continue
            self._ltp[inst.symbol] = t.ltp
            closed = self.builder.on_tick(inst.symbol, t.ts or now, t.ltp, t.cum_volume, t.oi)
            if closed:
                self._pending += closed

    async def on_clock(self, now: datetime) -> None:
        """Called about once a second: close due bars, write them, publish events, flush LTP, watchdog."""
        grace = self.md.candle_close_grace_s
        closed_1m = self._pending + self.builder.close_due(now, grace)
        self._pending = []
        self.agg.add(closed_1m)
        higher = self.agg.close_due(now, grace, self.builder.first_minute)
        bars = closed_1m + [b for iv in higher.values() for b in iv]
        if bars:
            await self.sink.write_bars(bars)
        for iv, group in (("1m", closed_1m), *higher.items()):
            for ts in sorted({b.ts for b in group}):
                await self.sink.publish_closed(iv, ts, sum(1 for b in group if b.ts == ts))

        if self._ltp and (
            self._last_ltp_flush is None
            or (now - self._last_ltp_flush).total_seconds() * 1000 >= self.md.ltp_flush_ms
        ):
            prices, self._ltp = self._ltp, {}
            self._last_ltp_flush = now
            await self.sink.set_ltp(prices)

        if self.builder.in_session(now):
            silent = (
                self.last_tick_at is None
                or (now - self.last_tick_at).total_seconds() > self.md.no_tick_alert_s
            )
            if silent and self.feed_up is not False:
                self.feed_up = False
                log.error(
                    "no ticks in session: card generation must pause",
                    extra={"alert": True, "no_tick_alert_s": self.md.no_tick_alert_s},
                )
                await self.sink.set_feed_status("down", "no ticks")
            elif not silent and self.feed_up is not True:
                self.feed_up = True
                log.info("kite feed up")
                await self.sink.set_feed_status("up", "")


class RedisDbSink:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], redis: Redis, stream_maxlen: int):
        self._sessions = sessions
        self._redis = redis
        self._maxlen = stream_maxlen

    async def write_bars(self, bars: list[Bar]) -> None:
        async with self._sessions.begin() as s:
            await market_repo.upsert_candles(s, bars, overwrite=False)

    async def publish_closed(self, interval: str, ts: datetime, count: int) -> None:
        with contextlib.suppress(Exception):
            await self._redis.xadd(
                CANDLE_STREAM,
                {"interval": interval, "ts": ts.isoformat(), "count": count},
                maxlen=self._maxlen,
                approximate=True,
            )

    async def set_ltp(self, prices: dict[str, float]) -> None:
        try:
            async with self._redis.pipeline(transaction=False) as p:
                for sym, px in prices.items():
                    p.set(f"ltp:{sym}", px, ex=LTP_TTL_S)
                await p.execute()
        except Exception:
            log.warning("ltp write failed", exc_info=True)

    async def set_feed_status(self, status: str, detail: str) -> None:
        with contextlib.suppress(Exception):
            await self._redis.hset(
                "feed:kite", mapping={"status": status, "detail": detail, "at": datetime.now(IST).isoformat()}
            )


# -- reference data -------------------------------------------------------------------------------


async def refresh_reference(
    sessions: async_sessionmaker[AsyncSession], kite: KiteRest, cfg: AppConfig, today: date
) -> int:
    nse = await kite.instruments("NSE")
    nfo = await kite.instruments("NFO")
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.get(cfg.fyers.symbol_master)
        r.raise_for_status()
        fyers_eq = parse_symbol_master(r.text)
    ref = build_reference(nse, nfo, fyers_eq, cfg.market_data, today)
    async with sessions.begin() as s:
        await market_repo.upsert_instruments(s, ref.instruments)
        await market_repo.replace_universe(s, today, ref.universe)
    log.info(
        "reference refreshed", extra={"universe": len(ref.universe), "instruments": len(ref.instruments)}
    )
    return len(ref.universe)


async def load_stream_instruments(
    sessions: async_sessionmaker[AsyncSession], today: date, nearest: bool = False
) -> list[StreamInstrument]:
    """Stocks, current futures and indices of the universe as of ``today``. ``nearest``: for a past day
    before the first recorded universe, use the earliest one (history repair), not indices alone."""
    async with sessions() as s:
        uni = await market_repo.universe_as_of(s, today)
        if not uni and nearest:
            first = await market_repo.first_universe_date(s)
            uni = await market_repo.universe_as_of(s, first) if first else []
        symbols = [u.symbol for u in uni] + [u.future_symbol for u in uni if u.future_symbol]
        rows = await market_repo.instruments(s, symbols) + await market_repo.index_instruments(s)
    return [StreamInstrument(r.symbol, r.token, r.instrument_type) for r in rows if r.token]


# -- historical fills -----------------------------------------------------------------------------


async def fill_from_kite(
    sessions: async_sessionmaker[AsyncSession],
    kite: KiteRest,
    instruments: list[StreamInstrument],
    start: datetime,
    end: datetime,
    overwrite: bool,
    session_open: time,
    session_close: time,
) -> int:
    """Fetch 1m candles in [start, end) for each instrument, derive complete 5m / 15m, store them."""
    total = 0
    for inst in instruments:
        try:
            bars = await kite.historical(
                inst.symbol, inst.token, "1m", start, end - timedelta(seconds=1), oi=inst.kind == "FUT"
            )
        except KiteTokenError:
            raise
        except KiteError as e:
            log.warning("kite historical failed", extra={"symbol": inst.symbol, "error": str(e)})
            continue
        bars = [b for b in bars if session_open <= b.ts.astimezone(IST).time() < session_close and b.ts < end]
        out = list(bars)
        for iv, m in INTERVAL_MINUTES.items():
            if iv != "1m":
                out += [b for b in resample(bars, iv) if b.ts + timedelta(minutes=m) <= end]
        async with sessions.begin() as s:
            total += await market_repo.upsert_candles(s, out, overwrite=overwrite)
    return total


async def eod_reconcile(
    sessions: async_sessionmaker[AsyncSession], kite: KiteRest, cfg: AppConfig, day: date
) -> None:
    instruments = await load_stream_instruments(sessions, day, nearest=True)
    o, c = cfg.session.market_open, cfg.session.market_close
    n = await fill_from_kite(sessions, kite, instruments, _at(day, o), _at(day, c), True, o, c)
    daily: list[Bar] = []
    for inst in instruments:
        try:
            daily += await kite.historical(
                inst.symbol, inst.token, "1d", _at(day, time(0)), _at(day, c), oi=inst.kind == "FUT"
            )
        except KiteError as e:
            if isinstance(e, KiteTokenError):
                raise
            log.warning("kite daily candle failed", extra={"symbol": inst.symbol, "error": str(e)})
    async with sessions.begin() as s:
        await market_repo.upsert_candles(s, daily, overwrite=True)
    log.info("eod reconcile done", extra={"day": day.isoformat(), "intraday_rows": n, "daily": len(daily)})


async def missed_days(
    sessions: async_sessionmaker[AsyncSession], calendar: TradingCalendar, cfg: AppConfig, today: date
) -> list[date]:
    """Past trading days (up to ``repair_days`` back) whose EOD reconcile never ran: fewer than 90% of
    the day's stocks and indices have a daily candle. Days before the first universe are skipped."""
    out = []
    for back in range(cfg.market_data.repair_days, 0, -1):
        day = today - timedelta(days=back)
        if not calendar.is_trading_day(day):
            continue
        # Futures are left out of the check: an expired contract has no Kite history.
        symbols = [
            i.symbol for i in await load_stream_instruments(sessions, day, nearest=True) if i.kind != "FUT"
        ]
        if not symbols:
            continue
        async with sessions() as s:
            have = await market_repo.daily_candle_count(s, ist_midnight(day), symbols)
        if have < 0.9 * len(symbols):
            out.append(day)
    return out


async def repair_missed_days(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    kite: KiteRest,
    calendar: TradingCalendar,
    cfg: AppConfig,
    today: date,
) -> list[date]:
    """Re-run the EOD reconcile for each missed day (PC off over a close, Kite not logged in, network).
    Each day is tried once per run of this job; a day that still fails is logged, not retried forever."""
    done = []
    for day in await missed_days(sessions, calendar, cfg, today):
        key = f"job:repair:{day.isoformat()}"
        if await redis.exists(key):
            continue
        log.info("repairing missed trading day from Kite", extra={"day": day.isoformat()})
        await eod_reconcile(sessions, kite, cfg, day)
        await redis.set(key, "1", ex=2 * 86400)
        done.append(day)
    return done


# -- supervisor -----------------------------------------------------------------------------------


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=max(0.0, seconds))


async def _run_connection(
    service: MarketDataService,
    cfg: AppConfig,
    api_key: str,
    access_token: str,
    clock: Clock,
    stop: asyncio.Event,
    window_end: datetime,
) -> bool:
    """Stream until the socket drops, the window ends or stop is set. Returns True if the socket dropped."""
    tokens = list(service.by_token)

    async def consume() -> None:
        async for batch in stream_ticks(cfg.kite.ws, api_key, access_token, tokens):
            service.on_ticks(batch, clock.now())

    async def clock_loop() -> None:
        while clock.now() < window_end and not stop.is_set():
            await service.on_clock(clock.now())
            await _sleep(stop, 1)

    consumer = asyncio.create_task(consume())
    ticker = asyncio.create_task(clock_loop())
    done, pending = await asyncio.wait({consumer, ticker}, return_when=asyncio.FIRST_COMPLETED)
    for t in pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    await service.on_clock(clock.now() + timedelta(minutes=1))  # flush bars still open
    for t in done:
        if exc := t.exception():
            raise exc
    return consumer in done


async def run_market_data(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    store: SessionStore,
    calendar: TradingCalendar,
    cfg: AppConfig,
    clock: Clock,
    api_key: str,
    stop: asyncio.Event,
) -> None:
    md, s = cfg.market_data, cfg.session
    sink = RedisDbSink(sessions, redis, cfg.ingest.stream_maxlen)
    no_session_alerted: date | None = None
    failures = 0
    last_gapfill = 0.0

    while not stop.is_set():
        now = clock.now()
        today = now.astimezone(IST).date()
        window_start, window_end = _at(today, md.stream_window[0]), _at(today, md.stream_window[1])
        if not (calendar.is_trading_day(today) and window_start <= now < window_end):
            await _sleep(stop, 30)
            continue

        sess = await store.load("kite", now)
        if sess is None:
            if no_session_alerted != today:
                no_session_alerted = today
                log.error(
                    "No Kite session: no market data and no cards. Run: python -m app.ingest.login kite",
                    extra={"alert": True},
                )
                await sink.set_feed_status("down", "no kite session")
            await _sleep(stop, 60)
            continue

        kite = KiteRest(cfg.kite, api_key, sess.access_token)
        gapfill: asyncio.Task | None = None
        try:
            instruments = await load_stream_instruments(sessions, today)
            if not instruments:
                await refresh_reference(sessions, kite, cfg, today)
                instruments = await load_stream_instruments(sessions, today)
            service = MarketDataService(instruments, cfg, sink)
            session_open = _at(today, s.market_open)
            if now > session_open + timedelta(minutes=1) and _time.monotonic() - last_gapfill > 600:
                last_gapfill = _time.monotonic()
                end = min(floor_ts(now, 1), _at(today, s.market_close))
                gapfill = asyncio.create_task(
                    fill_from_kite(
                        sessions, kite, instruments, session_open, end, False, s.market_open, s.market_close
                    )
                )
            dropped = await _run_connection(service, cfg, api_key, sess.access_token, clock, stop, window_end)
            failures = 0 if service.last_tick_at else failures + 1
            if dropped:
                await sink.set_feed_status("down", "reconnecting")
        except (KiteAuthError, KiteTokenError) as e:
            log.error(
                "Kite token rejected; log in again: python -m app.ingest.login kite",
                extra={"alert": True, "error": str(e)},
            )
            await sink.set_feed_status("down", "kite token rejected")
            await _sleep(stop, 60)
            continue
        except Exception as e:
            failures += 1
            log.warning(
                "market data stream error", extra={"error": f"{type(e).__name__}: {e}"}, exc_info=True
            )
        finally:
            if gapfill is not None:
                try:
                    log.info("gap-fill done", extra={"rows": await gapfill})
                except Exception as e:
                    log.warning("gap-fill failed", extra={"error": f"{type(e).__name__}: {e}"})
            await kite.aclose()
        if not stop.is_set() and clock.now() < window_end:
            await _sleep(stop, backoff_delay(max(failures, 1), 2, 60))


async def _reference_job(
    sessions, redis, store: SessionStore, calendar, cfg: AppConfig, api_key: str, now: datetime
) -> bool:
    sess = await store.load("kite", now)  # the instrument dump is public; a token is used if present
    kite = KiteRest(cfg.kite, api_key, sess.access_token if sess else None)
    try:
        await refresh_reference(sessions, kite, cfg, now.astimezone(IST).date())
    finally:
        await kite.aclose()
    return True


async def _eod_job(
    sessions, redis, store: SessionStore, calendar, cfg: AppConfig, api_key: str, now: datetime
) -> bool:
    sess = await store.load("kite", now)
    if sess is None:
        raise KiteTokenError("no Kite session for the EOD reconcile")
    kite = KiteRest(cfg.kite, api_key, sess.access_token)
    try:
        await eod_reconcile(sessions, kite, cfg, now.astimezone(IST).date())
    finally:
        await kite.aclose()
    return True


async def _repair_job(
    sessions, redis, store: SessionStore, calendar, cfg: AppConfig, api_key: str, now: datetime
) -> bool:
    """Missed trading days' candles. Waits quietly for the day's Kite login (False: not done yet)."""
    sess = await store.load("kite", now)
    if sess is None:
        return False
    kite = KiteRest(cfg.kite, api_key, sess.access_token)
    try:
        days = await repair_missed_days(sessions, redis, kite, calendar, cfg, now.astimezone(IST).date())
    finally:
        await kite.aclose()
    if days:
        log.info("missed trading days repaired", extra={"days": [d.isoformat() for d in days]})
    return True


async def _option_repair_job(
    sessions, redis, store: SessionStore, calendar, cfg: AppConfig, api_key: str, now: datetime
) -> bool:
    sess = await store.load("kite", now)
    if sess is None:
        return False
    kite = KiteRest(cfg.kite, api_key, sess.access_token)
    try:
        await repair_option_chain(sessions, kite, calendar, cfg, now)
    finally:
        await kite.aclose()
    return True


async def run_daily_jobs(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    store: SessionStore,
    calendar: TradingCalendar,
    cfg: AppConfig,
    clock: Clock,
    api_key: str,
    stop: asyncio.Event,
) -> None:
    """Daily market-data jobs on trading days, each once a day after its time (or at startup if it
    has not run today):

    - reference refresh (06:00), then the repair of missed trading days (needs the day's Kite login),
    - EOD reconcile after the close, then the option-chain repair (fills snapshot gaps from Kite).

    A failed job is retried after a 15-minute cooldown, so a broken source raises one alert per try.
    A job that returns False is waiting (no Kite login yet) and is checked again each minute.
    """
    md = cfg.market_data
    jobs = [
        ("reference", md.reference_refresh_at, _reference_job),
        ("repair", md.reference_refresh_at, _repair_job),
        ("eod", md.eod_reconcile_at, _eod_job),
    ]
    if md.option_repair_at is not None:
        jobs.append(("option_repair", md.option_repair_at, _option_repair_job))
    while not stop.is_set():
        now = clock.now()
        today = now.astimezone(IST).date()
        if calendar.is_trading_day(today):
            for name, at, job in jobs:
                if now < _at(today, at) or await redis.exists(f"job:{name}:{today}", f"job:{name}:cooldown"):
                    continue
                try:
                    if await job(sessions, redis, store, calendar, cfg, api_key, now):
                        await redis.set(f"job:{name}:{today}", "1", ex=3 * 86400)
                except Exception as e:
                    log.error(
                        f"daily job {name} failed; retry in 15 min",
                        extra={"error": f"{type(e).__name__}: {e}", "alert": True},
                        exc_info=True,
                    )
                    await redis.set(f"job:{name}:cooldown", "1", ex=900)
        await _sleep(stop, 60)
