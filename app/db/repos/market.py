"""Repositories for instruments, universe, candles and broker sessions."""

from __future__ import annotations

import math
import time as _time
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import (
    BrokerSession,
    Candle,
    CorporateAction,
    EventCluster,
    Instrument,
    ParticipantOi,
    PriceBand,
    TradeCard,
    Universe,
)
from app.ingest.candles import INTERVAL_SECONDS, Bar

_CHUNK = 2000  # 10 columns per candle row: 20k bind parameters
IST = ZoneInfo("Asia/Kolkata")
ADJUSTING = ("split", "bonus")  # price-changing actions with a factor (dividends are not adjusted)


# -- split / bonus back-adjustment (HLD §5.1.4) ------------------------------------------------------------
# Stored candles stay as recorded. Readers get bars before an ex-date divided by the action's factor (volume
# multiplied), so indicators never see a split as a crash. A source that already delivered adjusted history
# (a backfill fetched after the ex-date) is detected from the data: the action is applied only where the
# stored series still jumps across the ex-date.


def _ex_start(ex: date) -> datetime:
    return datetime.combine(ex, time(0), IST)


async def _still_raw(session: AsyncSession, symbol: str, interval: str, ex: date, factor: float) -> bool:
    """Does the stored series still jump across the ex-date (last close before vs first open after)?"""
    start = _ex_start(ex)
    before = await session.scalar(
        select(Candle.c).where(Candle.symbol == symbol, Candle.interval == interval, Candle.ts < start)
        .order_by(Candle.ts.desc()).limit(1)
    )  # fmt: skip
    after = await session.scalar(
        select(Candle.o).where(Candle.symbol == symbol, Candle.interval == interval, Candle.ts >= start)
        .order_by(Candle.ts).limit(1)
    )  # fmt: skip
    if before is None:
        return False  # nothing before the ex-date to adjust
    if after is None or after <= 0:
        return True  # recorded before the ex-date: raw
    return before / after > math.sqrt(factor)  # closer to the factor than to no jump


async def adjustments(
    session: AsyncSession, symbol: str, interval: str, t: datetime
) -> list[tuple[date, float]]:
    """(ex-date, factor) of splits and bonuses gone ex by ``t`` that the stored ``interval`` series needs.

    Point in time by the ex-date: once a stock trades ex, the whole market prices it adjusted."""
    day = ensure_utc(t).astimezone(IST).date()
    rows = (
        await session.execute(
            select(CorporateAction.ex_date, CorporateAction.adjustment_factor).where(
                CorporateAction.symbol == symbol,
                CorporateAction.action_type.in_(ADJUSTING),
                CorporateAction.adjustment_factor > 0,
                CorporateAction.adjustment_factor != 1,
                CorporateAction.ex_date <= day,
            )
        )
    ).all()
    return [(ex, f) for ex, f in rows if await _still_raw(session, symbol, interval, ex, f)]


def adjust(rows: Sequence[Candle], adj: Sequence[tuple[date, float]]) -> list[Candle]:
    """Copies of ``rows``, bars before each ex-date divided by its factor (pure; the rows are untouched)."""
    if not adj:
        return list(rows)
    out = []
    for r in rows:
        f = math.prod(k for ex, k in adj if r.ts < _ex_start(ex))
        if f == 1:
            out.append(r)
            continue
        out.append(
            Candle(
                symbol=r.symbol,
                interval=r.interval,
                ts=r.ts,
                o=r.o / f,
                h=r.h / f,
                l=r.l / f,
                c=r.c / f,
                volume=int(round(r.volume * f)),
                oi=r.oi,
                source=r.source,
            )  # fmt: skip
        )
    return out


_ADJ_CACHE: dict[str, tuple[float, frozenset[str]]] = {}
_ADJ_TTL_S = 60.0


async def _symbols_with_actions(session: AsyncSession) -> frozenset[str]:
    """Symbols with any split or bonus on record, cached a minute (most reads skip the per-symbol query)."""
    hit = _ADJ_CACHE.get("symbols")
    if hit is not None and _time.monotonic() - hit[0] < _ADJ_TTL_S:
        return hit[1]
    rows = await session.scalars(
        select(CorporateAction.symbol)
        .where(CorporateAction.action_type.in_(ADJUSTING), CorporateAction.adjustment_factor > 0)
        .distinct()
    )
    syms = frozenset(rows.all())
    _ADJ_CACHE["symbols"] = (_time.monotonic(), syms)
    return syms


async def adjusted(session: AsyncSession, rows: list[Candle], t: datetime) -> list[Candle]:
    if not rows or rows[0].ts >= _ex_start(ensure_utc(t).astimezone(IST).date()):
        return rows  # all from today: no ex-date can fall inside
    if rows[0].symbol not in await _symbols_with_actions(session):
        return rows
    return adjust(rows, await adjustments(session, rows[0].symbol, rows[0].interval, t))


async def ex_today_factors(session: AsyncSession, symbols: Sequence[str], day: date) -> dict[str, float]:
    """Combined split / bonus factor of stocks going ex on ``day`` (for the change against yesterday)."""
    if not symbols:
        return {}
    rows = await session.execute(
        select(CorporateAction.symbol, CorporateAction.adjustment_factor).where(
            CorporateAction.symbol.in_(list(symbols)),
            CorporateAction.action_type.in_(ADJUSTING),
            CorporateAction.adjustment_factor > 0,
            CorporateAction.ex_date == day,
        )
    )
    out: dict[str, float] = {}
    for sym, f in rows.all():
        out[sym] = out.get(sym, 1.0) * f
    return out


async def upsert_instruments(session: AsyncSession, rows: list[dict]) -> None:
    if not rows:
        return
    stmt = pg_insert(Instrument).values(rows)
    cols = [c for c in rows[0] if c != "symbol"]
    stmt = stmt.on_conflict_do_update(
        index_elements=["symbol"], set_={**{c: stmt.excluded[c] for c in cols}, "updated_at": func.now()}
    )
    await session.execute(stmt)


async def replace_universe(session: AsyncSession, day: date, rows: list[dict]) -> None:
    await session.execute(delete(Universe).where(Universe.date == day))
    if rows:
        await session.execute(pg_insert(Universe).values(rows))


async def universe_as_of(session: AsyncSession, day: date) -> list[Universe]:
    """Universe of the latest date on or before ``day`` (point in time)."""
    latest = await session.scalar(select(func.max(Universe.date)).where(Universe.date <= day))
    if latest is None:
        return []
    return list((await session.scalars(select(Universe).where(Universe.date == latest))).all())


async def first_universe_date(session: AsyncSession) -> date | None:
    return await session.scalar(select(func.min(Universe.date)))


async def universe_symbols_nearest(session: AsyncSession, day: date) -> set[str]:
    """Universe symbols as of ``day``; before the first recorded universe, the earliest one (the F&O list
    changes monthly, so it is the best available stand-in for those first days)."""
    rows = await universe_as_of(session, day)
    if not rows:
        first = await session.scalar(select(func.min(Universe.date)))
        if first is None:
            return set()
        rows = await universe_as_of(session, first)
    return {u.symbol for u in rows}


async def instruments(session: AsyncSession, symbols: Sequence[str]) -> list[Instrument]:
    return list((await session.scalars(select(Instrument).where(Instrument.symbol.in_(symbols)))).all())


async def bands_as_of(
    session: AsyncSession, symbols: Sequence[str], t: datetime, day_start: datetime
) -> dict[str, tuple[float, float]]:
    """{symbol: (lower, upper)}: each stock's latest price band recorded in [day_start, t]."""
    if not symbols:
        return {}
    stmt = (
        select(PriceBand.symbol, PriceBand.lower, PriceBand.upper)
        .where(PriceBand.symbol.in_(symbols))
        .where(PriceBand.ts >= ensure_utc(day_start), PriceBand.ts <= ensure_utc(t))
        .order_by(PriceBand.ts)
    )
    return {sym: (lo, hi) for sym, lo, hi in await session.execute(stmt)}  # the latest one wins


async def save_bands(
    session: AsyncSession, bands: dict[str, tuple[float, float]], ts: datetime, day_start: datetime
) -> int:
    """Record the bands that differ from each stock's latest one today; returns how many were stored."""
    known = await bands_as_of(session, list(bands), ts, day_start)
    rows = [
        {"symbol": s, "ts": ensure_utc(ts), "lower": lo, "upper": hi}
        for s, (lo, hi) in bands.items()
        if known.get(s) != (lo, hi)
    ]
    if rows:
        await session.execute(pg_insert(PriceBand).values(rows).on_conflict_do_nothing())
    return len(rows)


OPEN_CARD_STATUSES = ("new", "triggered", *(f"tp{i}" for i in range(1, 10)))


async def backup_feed_focus(session: AsyncSession, day: date, news_since: datetime) -> list[str]:
    """Stocks the backup feed streams first: those with a live card today (newest first), then those
    with news since ``news_since`` (latest news first)."""
    cards = await session.execute(
        select(TradeCard.symbol)
        .where(TradeCard.trading_day == day, TradeCard.replay_id.is_(None),
               TradeCard.status.in_(OPEN_CARD_STATUSES))
        .order_by(TradeCard.approved_at.desc())
    )  # fmt: skip
    sym = func.unnest(EventCluster.symbols).label("sym")
    inner = (
        select(sym, EventCluster.last_item_at.label("at"))
        .where(EventCluster.scope == "stock", EventCluster.last_item_at >= news_since)
        .subquery()
    )
    news = await session.execute(
        select(inner.c.sym).group_by(inner.c.sym).order_by(func.max(inner.c.at).desc())
    )
    return list(dict.fromkeys([r[0] for r in cards] + [r[0] for r in news]))


async def index_instruments(session: AsyncSession) -> list[Instrument]:
    return list(
        (await session.scalars(select(Instrument).where(Instrument.instrument_type == "INDEX"))).all()
    )


async def upsert_candles(session: AsyncSession, bars: Sequence[Bar], overwrite: bool) -> int:
    """Insert candles. ``overwrite`` replaces existing rows (EOD reconcile); else keeps them (gap-fill)."""
    rows = list({(b.symbol, b.interval, b.ts): b.row() for b in bars}.values())
    n = 0
    for k in range(0, len(rows), _CHUNK):
        stmt = pg_insert(Candle).values(rows[k : k + _CHUNK])
        if overwrite:
            stmt = stmt.on_conflict_do_update(
                index_elements=["symbol", "interval", "ts"],
                set_={c: stmt.excluded[c] for c in ("o", "h", "l", "c", "volume", "oi", "source")},
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=["symbol", "interval", "ts"])
        n += (await session.execute(stmt)).rowcount or 0
    return n


async def last_candle_ts(session: AsyncSession, symbol: str, interval: str) -> datetime | None:
    return await session.scalar(
        select(func.max(Candle.ts)).where(Candle.symbol == symbol, Candle.interval == interval)
    )


async def candles_as_of(
    session: AsyncSession, symbol: str, interval: str, t: datetime, limit: int, available_delay_s: float
) -> list[Candle]:
    """Point-in-time read (HLD §5.1.6): a candle is usable from its close plus the ingest delay."""
    cutoff = ensure_utc(t) - timedelta(seconds=INTERVAL_SECONDS[interval] + available_delay_s)
    stmt = (
        select(Candle)
        .where(Candle.symbol == symbol, Candle.interval == interval, Candle.ts <= cutoff)
        .order_by(Candle.ts.desc())
        .limit(limit)
    )
    return await adjusted(session, list(reversed((await session.scalars(stmt)).all())), t)


async def daily_candle_count(session: AsyncSession, ts: datetime, symbols: Sequence[str]) -> int:
    """How many of ``symbols`` have a daily candle at ``ts`` (00:00 IST of the day)."""
    return (
        await session.scalar(
            select(func.count()).where(
                Candle.interval == "1d", Candle.ts == ts, Candle.symbol.in_(list(symbols))
            )
        )
        or 0
    )


async def closes_between(
    session: AsyncSession, symbol: str, start: datetime, end: datetime
) -> list[tuple[datetime, float]]:
    """1-minute (ts, close) of a symbol in [start, end), oldest first."""
    stmt = (
        select(Candle.ts, Candle.c)
        .where(Candle.symbol == symbol, Candle.interval == "1m", Candle.ts >= start, Candle.ts < end)
        .order_by(Candle.ts)
    )
    return [(r[0], r[1]) for r in (await session.execute(stmt)).all()]


async def candle_counts(session: AsyncSession, interval: str) -> dict[str, tuple[int, datetime, datetime]]:
    rows = await session.execute(
        text("SELECT symbol, count(*), min(ts), max(ts) FROM candle WHERE interval = :iv GROUP BY symbol"),
        {"iv": interval},
    )
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


async def save_broker_session(
    session: AsyncSession,
    broker: str,
    token_enc: str,
    user_id: str | None,
    obtained_at: datetime,
    expires_at: datetime,
) -> None:
    session.add(
        BrokerSession(
            broker=broker,
            access_token_enc=token_enc,
            user_id=user_id,
            obtained_at=obtained_at,
            expires_at=expires_at,
        )
    )


async def latest_broker_session(session: AsyncSession, broker: str, now: datetime) -> BrokerSession | None:
    stmt = (
        select(BrokerSession)
        .where(BrokerSession.broker == broker, BrokerSession.expires_at > now)
        .order_by(BrokerSession.obtained_at.desc())
        .limit(1)
    )
    return await session.scalar(stmt)


async def universe_rows(session: AsyncSession, day: date) -> list[tuple[Universe, Instrument]]:
    latest = await session.scalar(select(func.max(Universe.date)).where(Universe.date <= day))
    if latest is None:
        return []
    stmt = (
        select(Universe, Instrument)
        .join(Instrument, Instrument.symbol == Universe.symbol)
        .where(Universe.date == latest)
        .order_by(Universe.symbol)
    )
    return [(u, i) for u, i in (await session.execute(stmt)).all()]


async def prev_daily_close(
    session: AsyncSession, symbols: Sequence[str], before: datetime
) -> dict[str, float]:
    """Last daily close strictly before ``before`` per symbol."""
    if not symbols:
        return {}
    rows = await session.execute(
        text(
            "SELECT DISTINCT ON (symbol) symbol, c FROM candle "
            "WHERE interval = '1d' AND symbol = ANY(:s) AND ts < :b ORDER BY symbol, ts DESC"
        ),
        {"s": list(symbols), "b": before},
    )
    return {r[0]: r[1] for r in rows}


async def minute_bars_between(
    session: AsyncSession, symbols: Sequence[str], start: datetime, end: datetime
) -> list[Candle]:
    """1-minute candles of ``symbols`` that start in [start, end), oldest first."""
    stmt = (
        select(Candle)
        .where(Candle.interval == "1m", Candle.symbol.in_(list(symbols)), Candle.ts >= start, Candle.ts < end)
        .order_by(Candle.symbol, Candle.ts)
    )
    return list((await session.scalars(stmt)).all())


async def prev_bhavcopy_close(session: AsyncSession, symbols: Sequence[str], day: date) -> dict[str, float]:
    """Close of the last NSE bhavcopy day before ``day`` per symbol (EQ series first)."""
    if not symbols:
        return {}
    rows = await session.execute(
        text(
            "SELECT DISTINCT ON (symbol) symbol, close FROM eq_bhavcopy "
            "WHERE symbol = ANY(:s) AND date < :d AND close IS NOT NULL "
            "ORDER BY symbol, date DESC, (series = 'EQ') DESC"
        ),
        {"s": list(symbols), "d": day},
    )
    return {r[0]: r[1] for r in rows}


async def candles_range(
    session: AsyncSession,
    symbol: str,
    interval: str,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[Candle]:
    """Latest ``limit`` candles in [start, end], returned oldest first (dashboard view)."""
    stmt = select(Candle).where(Candle.symbol == symbol, Candle.interval == interval)
    if start:
        stmt = stmt.where(Candle.ts >= start)
    if end:
        stmt = stmt.where(Candle.ts <= end)
    rows = (await session.scalars(stmt.order_by(Candle.ts.desc()).limit(limit))).all()
    return await adjusted(session, list(reversed(rows)), end or datetime.now(IST))


async def record_broker_check(
    session: AsyncSession, session_id: int, now: datetime, rejected: bool, detail: str | None = None
) -> None:
    """Result of a token check: refused by the broker (``rejected``) or working. A new login is a new row."""
    values: dict = {"checked_at": now, "check_detail": detail}
    values["rejected_at"] = now if rejected else None
    stmt = update(BrokerSession).where(BrokerSession.id == session_id)
    if rejected:  # keep the first refusal time
        values["rejected_at"] = func.coalesce(BrokerSession.rejected_at, now)
    await session.execute(stmt.values(**values))


async def broker_session_status(session: AsyncSession, broker: str) -> BrokerSession | None:
    stmt = (
        select(BrokerSession).where(BrokerSession.broker == broker).order_by(BrokerSession.obtained_at.desc())
    )
    return await session.scalar(stmt.limit(1))


_OPTION_FLOW_SQL = text("""
with latest as (
  select distinct on (symbol) symbol, ts from oi_snapshot
  where symbol = any(:symbols) and fetched_at <= :t and ts >= :since and ce_chg_oi is not null
  order by symbol, ts desc
),
near as (
  select o.symbol, o.ts, o.ce_oi, o.ce_chg_oi, o.pe_oi, o.pe_chg_oi,
         row_number() over (partition by o.symbol order by abs(o.strike - o.underlying_value)) as rk
  from oi_snapshot o join latest l on l.symbol = o.symbol and l.ts = o.ts
  where o.underlying_value is not null
    and o.symbol = any(:symbols) and o.ts >= :since  -- implied by latest; lets the planner skip chunks
    and o.expiry = (select min(o2.expiry) from oi_snapshot o2 where o2.symbol = o.symbol and o2.ts = o.ts)
)
select symbol, max(ts), sum(ce_chg_oi), sum(pe_chg_oi), sum(ce_oi), sum(pe_oi), count(*),
       count(ce_chg_oi) + count(pe_chg_oi)
from near where rk <= :strikes group by symbol
""")


async def option_flow_as_of(
    session: AsyncSession, symbols: Sequence[str], t: datetime, max_age: timedelta, strikes: int
) -> dict[str, tuple[datetime, int, int, int, int]]:
    """{symbol: (snapshot time, call OI change, put OI change, call OI, put OI)} over the ``strikes`` strikes
    nearest the underlying, nearest expiry, from each stock's latest option chain fetched by ``t`` and taken
    no earlier than ``t - max_age`` (veto 9). OI changes are since the previous close (NSE's ``chg_oi``);
    a snapshot without them (rebuilt from Kite candles) is left out."""
    if not symbols:
        return {}
    rows = await session.execute(
        _OPTION_FLOW_SQL,
        {"symbols": list(symbols), "t": ensure_utc(t), "since": ensure_utc(t - max_age), "strikes": strikes},
    )
    return {
        sym: (ts, int(dce), int(dpe), int(ce or 0), int(pe or 0))
        for sym, ts, dce, dpe, ce, pe, n, with_chg in rows
        if with_chg == 2 * n and dce is not None and dpe is not None
    }


async def fii_index_long_share(session: AsyncSession, before: date, days: int) -> list[tuple[date, float]]:
    """FII long share of index futures (long / (long + short) contracts), oldest first, for the ``days``
    trading days before ``before`` (veto 9). A day's file is published that evening, so a decision during
    ``before`` sees only earlier days."""
    stmt = (
        select(ParticipantOi.date, ParticipantOi.long_contracts, ParticipantOi.short_contracts)
        .where(ParticipantOi.participant == "FII", ParticipantOi.segment == "future_index")
        .where(ParticipantOi.date < before)
        .order_by(ParticipantOi.date.desc())
        .limit(days)
    )
    rows = [(d, lo / (lo + sh)) for d, lo, sh in await session.execute(stmt) if lo + sh > 0]
    return rows[::-1]
