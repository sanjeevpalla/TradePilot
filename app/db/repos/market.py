"""Repositories for instruments, universe, candles and broker sessions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models import BrokerSession, Candle, Instrument, Universe
from app.ingest.candles import INTERVAL_SECONDS, Bar

_CHUNK = 2000  # 10 columns per candle row: 20k bind parameters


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
    return list(reversed((await session.scalars(stmt)).all()))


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
    return list(reversed(rows))


async def broker_session_status(session: AsyncSession, broker: str) -> BrokerSession | None:
    stmt = (
        select(BrokerSession).where(BrokerSession.broker == broker).order_by(BrokerSession.obtained_at.desc())
    )
    return await session.scalar(stmt.limit(1))
