"""Fill gaps in the intraday option chain (``oi_snapshot``) from Kite historical (HLD §5.1, §11).

NSE keeps no history of its option chain, so a snapshot missed while the PC was off, offline or
blocked cannot be fetched from NSE later. Kite keeps 1-minute candles with open interest for every
live F&O contract, so after the close the gaps are rebuilt from them:

- a gap is a stretch of the session with no snapshot for longer than twice the symbol's cadence
  (indices every ``interval_s``, stocks every ``interval_s * stock_batches``);
- rows are rebuilt on the same cadence for the strikes around the underlying price;
- OI and volume are converted from Kite's units to contracts (NSE's unit); IV is left empty
  (Kite has no IV); ``source`` is ``kite`` so a repaired row is never mistaken for an NSE one;
- ``fetched_at`` is the repair time, so a replay never sees a repaired row before it existed.

Contracts that expired since the gap are gone from Kite's instrument list: those gaps stay.
"""

from __future__ import annotations

import bisect
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST
from app.core.config import AppConfig, SessionConfig
from app.db import models as m
from app.db.repos import datasets as repo
from app.db.repos import market as market_repo
from app.ingest.calendar import TradingCalendar
from app.ingest.candles import Bar
from app.ingest.kite import KiteError, KiteRest, KiteTokenError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Contract:
    name: str
    expiry: date
    strike: float
    side: str  # CE / PE
    token: int
    tradingsymbol: str
    lot_size: int


def option_contracts(nfo: list[dict[str, str]]) -> dict[tuple[str, date], list[Contract]]:
    """Kite NFO instrument dump -> live option contracts per (underlying, expiry)."""
    out: dict[tuple[str, date], list[Contract]] = defaultdict(list)
    for r in nfo:
        if r.get("segment") != "NFO-OPT" or r.get("instrument_type") not in ("CE", "PE"):
            continue
        try:
            c = Contract(
                name=(r.get("name") or "").strip(),
                expiry=date.fromisoformat(r["expiry"]),
                strike=float(r["strike"]),
                side=r["instrument_type"],
                token=int(r["instrument_token"]),
                tradingsymbol=r["tradingsymbol"],
                lot_size=max(1, int(float(r.get("lot_size") or 1))),
            )
        except (KeyError, ValueError):
            continue
        out[(c.name, c.expiry)].append(c)
    return out


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=IST)


def gap_grid(
    stamps: list[datetime], day: date, session: SessionConfig, cadence_s: int, until: datetime
) -> list[datetime]:
    """Snapshot times to rebuild: every ``cadence_s`` inside each gap longer than twice the cadence,
    between the open and min(close, until). Times are on whole minutes."""
    open_, close_ = _at(day, session.market_open), min(_at(day, session.market_close), until)
    step = timedelta(seconds=cadence_s)
    points = [open_ - step] + sorted(t for t in stamps if open_ <= t < close_) + [close_]
    grid: list[datetime] = []
    for a, b in zip(points, points[1:], strict=False):
        if b - a <= 2 * step:
            continue
        t = a + step
        while t <= b - step / 2:
            minute = t.replace(second=0, microsecond=0)
            if minute >= open_ + timedelta(minutes=1):
                grid.append(minute)
            t += step
    return sorted(set(grid))


def pick_strikes(strikes: list[float], low: float, high: float, each_side: int) -> list[float]:
    """Strikes covering [low, high] plus ``each_side`` more on both sides."""
    strikes = sorted(set(strikes))
    if not strikes:
        return []
    lo = max(0, bisect.bisect_left(strikes, low) - each_side)
    hi = min(len(strikes), bisect.bisect_right(strikes, high) + each_side)
    return strikes[lo:hi]


def rebuild_rows(
    symbol: str,
    expiry: date,
    day: date,
    grid: list[datetime],
    bars: dict[tuple[float, str], list[Bar]],
    lot_size: int,
    underlying: list[tuple[datetime, float]],
) -> list[dict[str, Any]]:
    """oi_snapshot rows at each grid time from 1-minute bars (previous session's bars included, for
    the change in OI). A snapshot at t uses the last bar that closed by t."""
    day_start = _at(day, time(0))
    u_ts = [t for t, _ in underlying]
    rows: dict[tuple[float, datetime], dict[str, Any]] = {}
    for (strike, side), series in bars.items():
        series = sorted(series, key=lambda b: b.ts)
        prev = [b for b in series if b.ts < day_start]
        today = [b for b in series if b.ts >= day_start]
        if not today:
            continue
        prev_oi = prev[-1].oi if prev and prev[-1].oi is not None else None
        closes_at = [b.ts + timedelta(minutes=1) for b in today]
        cum: list[int] = []
        total = 0
        for b in today:
            total += b.volume
            cum.append(total)
        p = side.lower()
        for t in grid:
            k = bisect.bisect_right(closes_at, t) - 1
            if k < 0:
                continue
            b = today[k]
            row = rows.setdefault(
                (strike, t),
                {
                    "symbol": symbol,
                    "expiry": expiry,
                    "strike": strike,
                    "ts": t,
                    "underlying_value": None,
                    "source": "kite",
                    **{
                        f"{s}_{f}": None
                        for s in ("ce", "pe")
                        for f in ("oi", "chg_oi", "volume", "iv", "ltp")
                    },
                },
            )
            row[f"{p}_ltp"] = b.c
            row[f"{p}_volume"] = cum[k] // lot_size
            if b.oi is not None:
                row[f"{p}_oi"] = b.oi // lot_size
                if prev_oi is not None:
                    row[f"{p}_chg_oi"] = (b.oi - prev_oi) // lot_size
            j = bisect.bisect_right(u_ts, t - timedelta(minutes=1)) - 1
            if j >= 0:
                row["underlying_value"] = underlying[j][1]
    return list(rows.values())


def _prev_trading_day(calendar: TradingCalendar, day: date) -> date:
    d = day - timedelta(days=1)
    while not calendar.is_trading_day(d):
        d -= timedelta(days=1)
    return d


async def _repair_symbol(
    sessions: async_sessionmaker[AsyncSession],
    kite: KiteRest,
    calendar: TradingCalendar,
    cfg: AppConfig,
    symbol: str,
    day: date,
    grid: list[datetime],
    expiries: list[tuple[date, list[Contract]]],
    each_side: int,
    now: datetime,
) -> int:
    s_cfg = cfg.session
    async with sessions() as s:
        underlying = await market_repo.closes_between(
            s, symbol, _at(day, s_cfg.market_open), _at(day, s_cfg.market_close)
        )
    if not underlying:
        log.warning("option repair: no underlying candles", extra={"symbol": symbol, "day": day.isoformat()})
        return 0
    in_gap = [px for t, px in underlying if grid[0] - timedelta(minutes=30) <= t <= grid[-1]] or [
        px for _, px in underlying
    ]
    start = _at(_prev_trading_day(calendar, day), time(15, 0))
    end = _at(day, s_cfg.market_close)
    total = 0
    for expiry, contracts in expiries:
        strikes = set(pick_strikes([c.strike for c in contracts], min(in_gap), max(in_gap), each_side))
        bars: dict[tuple[float, str], list[Bar]] = {}
        lot = contracts[0].lot_size
        for c in contracts:
            if c.strike not in strikes:
                continue
            try:
                bars[(c.strike, c.side)] = await kite.historical(
                    c.tradingsymbol, c.token, "1m", start, end, oi=True
                )
            except KiteTokenError:
                raise
            except KiteError as e:
                log.warning(
                    "option repair: history failed", extra={"contract": c.tradingsymbol, "error": str(e)}
                )
        rows = rebuild_rows(symbol, expiry, day, grid, bars, lot, underlying)
        if rows:
            async with sessions.begin() as s:
                total += await repo.upsert(
                    s,
                    m.OiSnapshot,
                    [{**r, "fetched_at": now} for r in rows],
                    ["symbol", "expiry", "strike", "ts"],
                    overwrite=False,  # an NSE snapshot is never replaced by a rebuilt one
                )
    return total


async def repair_option_chain(
    sessions: async_sessionmaker[AsyncSession],
    kite: KiteRest,
    calendar: TradingCalendar,
    cfg: AppConfig,
    now: datetime,
) -> int:
    """Fill snapshot gaps of the last ``option_repair_days`` trading days (today after the close)."""
    ds = cfg.datasets.get("nse_option_chain")
    if ds is None or not ds.enabled:
        return 0
    interval = ds.interval_s if isinstance(ds.interval_s, int) else (ds.interval_s or {}).get("session", 180)
    index_cadence = int(interval or 180)
    stock_cadence = index_cadence * max(1, int(ds.options.get("stock_batches", 5)))
    indices = list(ds.options.get("indices", []))
    rcfg = ds.options.get("repair", {}) or {}
    index_side, stock_side = (
        int(rcfg.get("index_strikes_each_side", 15)),
        int(rcfg.get("stock_strikes_each_side", 5)),
    )

    today = now.astimezone(IST).date()
    days = []
    d = today
    while len(days) < cfg.market_data.option_repair_days and d > today - timedelta(days=30):
        if calendar.is_trading_day(d) and (d < today or now >= _at(d, cfg.session.market_close)):
            days.append(d)
        d -= timedelta(days=1)
    if not days:
        return 0

    contracts = option_contracts(await kite.instruments("NFO"))
    total = 0
    for day in sorted(days):
        async with sessions() as s:
            stocks = await repo.universe_symbols(s, day) if ds.options.get("stocks") == "universe" else []
        for symbol, is_index in [(i, True) for i in indices] + [(x, False) for x in sorted(stocks)]:
            cadence = index_cadence if is_index else stock_cadence
            async with sessions() as s:
                stamps = await repo.oi_snapshot_times(
                    s, symbol, _at(day, time(0)), _at(day + timedelta(days=1), time(0))
                )
            grid = gap_grid(stamps, day, cfg.session, cadence, now)
            if not grid:
                continue
            n_exp = int(ds.options.get("index_expiries", 2)) if is_index else 1
            expiries = sorted((e, cs) for (name, e), cs in contracts.items() if name == symbol and e >= day)[
                :n_exp
            ]
            if not expiries:
                continue  # the contracts of that day have expired: Kite has no history left
            n = await _repair_symbol(
                sessions,
                kite,
                calendar,
                cfg,
                symbol,
                day,
                grid,
                expiries,
                index_side if is_index else stock_side,
                now,
            )
            total += n
            log.info(
                "option chain gap repaired",
                extra={"symbol": symbol, "day": day.isoformat(), "snapshots": len(grid), "rows": n},
            )
    return total
