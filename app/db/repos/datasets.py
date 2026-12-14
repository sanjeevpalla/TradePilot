"""Repositories for milestone 3 datasets: exchange data, derivatives and macro (HLD §8.2)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Base,
    FoBan,
    Instrument,
    MacroSnapshot,
    Mwpl,
    OiSnapshot,
    Surveillance,
    Universe,
)

_MAX_PARAMS = 30_000  # asyncpg allows 32,767 bind parameters per statement


async def upsert(
    session: AsyncSession,
    model: type[Base],
    rows: Sequence[dict[str, Any]],
    keys: Sequence[str],
    *,
    overwrite: bool = True,
    keep: Sequence[str] = (),
) -> int:
    """Insert rows; on a key conflict update them (``overwrite``) or leave the stored row.

    ``keep`` columns are never overwritten (e.g. ``first_seen_at``: the first sighting is the
    point-in-time availability).
    """
    if not rows:
        return 0
    rows = list({tuple(r[k] for k in keys): r for r in rows}.values())
    per_stmt = max(1, _MAX_PARAMS // len(rows[0]))
    for i in range(0, len(rows), per_stmt):
        chunk = rows[i : i + per_stmt]
        stmt = pg_insert(model).values(chunk)
        if overwrite:
            cols = [c for c in chunk[0] if c not in keys and c not in keep]
            stmt = stmt.on_conflict_do_update(
                index_elements=list(keys), set_={c: stmt.excluded[c] for c in cols}
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=list(keys))
        await session.execute(stmt)
    return len(rows)


async def last_date(session: AsyncSession, model: type[Base]) -> date | None:
    return await session.scalar(select(func.max(model.date)))  # type: ignore[attr-defined]


async def distinct_dates(session: AsyncSession, model: type[Base]) -> list[date]:
    return list((await session.scalars(select(model.date).distinct())).all())  # type: ignore[attr-defined]


async def macro_last_ts(session: AsyncSession, instrument: str) -> datetime | None:
    return await session.scalar(
        select(func.max(MacroSnapshot.ts)).where(MacroSnapshot.instrument == instrument)
    )


async def oi_snapshot_times(
    session: AsyncSession, symbol: str, start: datetime, end: datetime
) -> list[datetime]:
    """Distinct option-chain snapshot times of a symbol in [start, end)."""
    stmt = (
        select(OiSnapshot.ts)
        .where(OiSnapshot.symbol == symbol, OiSnapshot.ts >= start, OiSnapshot.ts < end)
        .distinct()
        .order_by(OiSnapshot.ts)
    )
    return list((await session.scalars(stmt)).all())


async def latest_universe_date(session: AsyncSession) -> date | None:
    return await session.scalar(select(func.max(Universe.date)))


async def universe_symbols(session: AsyncSession, day: date) -> list[str]:
    latest = await session.scalar(select(func.max(Universe.date)).where(Universe.date <= day))
    if latest is None:
        return []
    return list((await session.scalars(select(Universe.symbol).where(Universe.date == latest))).all())


ADV_DAYS = 30  # average daily traded value over the last N sessions before the day (veto 6)
ADV_MIN_DAYS = 5  # fewer sessions on record: no ADV (veto 6 notes it and passes)


async def adv_cr(
    session: AsyncSession,
    symbols: Sequence[str],
    day: date,
    days: int = ADV_DAYS,
    min_days: int = ADV_MIN_DAYS,
) -> dict[str, float]:
    """Average daily traded value in Rs crore over the last ``days`` sessions before ``day``.

    NSE's bhavcopy turnover (EQ series) first; stocks with too few bhavcopy days fall back to daily candles
    (close x volume). Only sessions before ``day``, so the value is known at the open."""
    if not symbols:
        return {}
    bhav = await session.execute(
        text(
            "SELECT symbol, avg(turnover_lacs) / 100, count(*) FROM ("
            "  SELECT symbol, turnover_lacs, row_number() OVER (PARTITION BY symbol ORDER BY date DESC) rn"
            "  FROM eq_bhavcopy WHERE symbol = ANY(:s) AND series = 'EQ' AND date < :d"
            "  AND turnover_lacs IS NOT NULL) x WHERE rn <= :n GROUP BY symbol"
        ),
        {"s": list(symbols), "d": day, "n": days},
    )
    out = {sym: float(v) for sym, v, n in bhav.all() if n >= min_days and v is not None}
    missing = [s for s in symbols if s not in out]
    if missing:
        candles = await session.execute(
            text(
                "SELECT symbol, avg(c * volume) / 1e7, count(*) FROM ("
                "  SELECT symbol, c, volume, row_number() OVER (PARTITION BY symbol ORDER BY ts DESC) rn"
                "  FROM candle WHERE interval = '1d' AND symbol = ANY(:s)"
                "  AND ts < (CAST(:d AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')) x"
                " WHERE rn <= :n GROUP BY symbol"
            ),
            {"s": missing, "d": day, "n": days},
        )
        out |= {sym: float(v) for sym, v, n in candles.all() if n >= min_days and v is not None}
    return out


async def apply_universe_flags(session: AsyncSession, day: date) -> int:
    """Copy the risk lists into the universe row of ``day`` (HLD §8.2 universe columns).

    The source tables stay the point-in-time record; these columns are the day's convenient view:
    ban list for that trade date, MWPL % at the previous close, ASM/GSM stage as last published, and the
    30-session average traded value (``adv_cr``, veto 6).
    """
    symbols = (await session.scalars(select(Universe.symbol).where(Universe.date == day))).all()
    if not symbols:
        return 0
    banned = set((await session.scalars(select(FoBan.symbol).where(FoBan.date == day))).all())
    mwpl_day = await session.scalar(select(func.max(Mwpl.date)).where(Mwpl.date < day))
    mwpl = (
        dict((await session.execute(select(Mwpl.symbol, Mwpl.mwpl_pct).where(Mwpl.date == mwpl_day))).all())
        if mwpl_day
        else {}
    )
    surv_day = await session.scalar(select(func.max(Surveillance.date)).where(Surveillance.date <= day))
    asm: dict[str, str] = {}
    gsm: dict[str, str] = {}
    if surv_day:
        rows = await session.execute(
            select(Surveillance.symbol, Surveillance.list, Surveillance.stage).where(
                Surveillance.date == surv_day
            )
        )
        for sym, lst, stage in rows:
            target = gsm if lst == "GSM" else asm
            target.setdefault(sym, stage or lst)
    adv = await adv_cr(session, symbols, day)
    for sym in symbols:
        await session.execute(
            update(Universe)
            .where(Universe.date == day, Universe.symbol == sym)
            .values(
                adv_cr=round(adv[sym], 2) if sym in adv else None,
                in_ban=sym in banned,
                mwpl_pct=mwpl.get(sym),
                asm_stage=asm.get(sym),
                gsm_stage=gsm.get(sym),
            )
        )
    return len(symbols)


async def set_instrument_sectors(
    session: AsyncSession, sectors: dict[str, tuple[str | None, str | None]]
) -> int:
    """Set instrument.sector / sector_index for stocks (from NSE index constituent files)."""
    n = 0
    for sym, (sector, sector_index) in sectors.items():
        res = await session.execute(
            update(Instrument)
            .where(Instrument.symbol == sym, Instrument.instrument_type == "EQ")
            .values(sector=sector, sector_index=sector_index)
        )
        n += res.rowcount or 0
    return n


async def dataset_counts(session: AsyncSession) -> dict[str, tuple[int, Any]]:
    """Row count and latest date/ts per dataset table, for the dashboard."""
    from app.db import models as m

    out: dict[str, tuple[int, Any]] = {}
    for name, model, col in (
        ("fo_ban", m.FoBan, m.FoBan.date),
        ("mwpl", m.Mwpl, m.Mwpl.date),
        ("surveillance", m.Surveillance, m.Surveillance.date),
        ("corporate_event", m.CorporateEvent, m.CorporateEvent.first_seen_at),
        ("corporate_action", m.CorporateAction, m.CorporateAction.first_seen_at),
        ("index_constituent", m.IndexConstituent, m.IndexConstituent.date),
        ("eq_bhavcopy", m.EqBhavcopy, m.EqBhavcopy.date),
        ("fo_bhavcopy", m.FoBhavcopy, m.FoBhavcopy.date),
        ("participant_oi", m.ParticipantOi, m.ParticipantOi.date),
        ("oi_snapshot", m.OiSnapshot, m.OiSnapshot.ts),
        ("macro_snapshot", m.MacroSnapshot, m.MacroSnapshot.fetched_at),
    ):
        count, latest = (await session.execute(select(func.count(), func.max(col)).select_from(model))).one()
        out[name] = (count, latest)
    return out
