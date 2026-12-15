"""NSE symbol changes applied to the market-history tables.

A renamed stock's earlier rows are stored under its old symbol (archives, Fyers history, live candles). Each
change renames the rows of the old symbol dated before its effective date, so the stock has one history;
rows from the effective date on are left alone, so a symbol NSE later gives to another company is not
touched. Where a row exists under both names (Kite fetches history by token, under the new name), the new
one wins and the old duplicate is deleted. What TradePilot did at the time (candidates, cards, journal,
broker trades, news) keeps the symbol of the day.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import NamedTuple

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import IST
from app.db.models import SymbolChange


@dataclass(frozen=True)
class _Table:
    name: str
    when: str  # the column compared with the effective date
    keys: tuple[str, ...] | None  # the rest of the primary key; None: an id key (no duplicates possible)
    ts: bool = False  # ``when`` is a timestamp: compared with the effective date's IST midnight


TABLES = (
    _Table("candle", "ts", ("interval", "ts"), ts=True),
    _Table("oi_snapshot", "ts", ("expiry", "strike", "ts"), ts=True),
    _Table("eq_bhavcopy", "date", ("date", "series")),
    _Table("fo_bhavcopy", "date", ("date", "instrument", "expiry")),
    _Table("mwpl", "date", ("date",)),
    _Table("fo_ban", "date", ("date",)),
    _Table("surveillance", "date", ("date", "list", "code")),
    _Table("universe", "date", ("date",)),
    _Table("index_constituent", "date", ("date", "index_symbol")),
    _Table("corporate_action", "ex_date", None),
    _Table("corporate_event", "event_date", None),
)


class Change(NamedTuple):
    old: str
    new: str
    effective: date


async def changes(session: AsyncSession) -> list[Change]:
    rows = await session.execute(
        select(SymbolChange.old_symbol, SymbolChange.new_symbol, SymbolChange.effective).order_by(
            SymbolChange.effective, SymbolChange.old_symbol
        )
    )
    return [Change(*r) for r in rows.all()]


async def apply_symbol_changes(session: AsyncSession, only: Sequence[Change] | None = None) -> dict[str, int]:
    """Rename old-symbol rows dated before each change, oldest change first (chains A -> B -> C follow).
    Returns rows renamed (and duplicates dropped) per "old->new". Idempotent: run it daily and after every
    backfill. ``only``: these changes instead of the stored ones (tests)."""
    todo = list(only) if only is not None else await changes(session)
    if not todo:
        return {}
    # a rename decompresses only that symbol's segments, but TimescaleDB caps decompression per statement
    await session.execute(text("SET LOCAL timescaledb.max_tuples_decompressed_per_dml_transaction = 0"))
    olds = sorted({c.old for c in todo})
    present: dict[str, set[str]] = {}
    for t in TABLES:
        found = await session.execute(
            text(f"SELECT DISTINCT symbol FROM {t.name} WHERE symbol = ANY(:olds)"), {"olds": olds}
        )
        present[t.name] = {r[0] for r in found}
    done: dict[str, int] = {}
    for c in todo:
        n = 0
        for t in TABLES:
            if c.old not in present[t.name]:
                continue
            when: date | datetime = datetime.combine(c.effective, time(0), IST) if t.ts else c.effective
            args = {"old": c.old, "new": c.new, "when": when}
            same = " AND ".join(f"n.{k} = o.{k}" for k in t.keys or ())
            clash = (
                f" AND NOT EXISTS (SELECT 1 FROM {t.name} n WHERE n.symbol = :new AND {same})"
                if t.keys
                else ""
            )
            moved = await session.execute(
                text(
                    f"UPDATE {t.name} o SET symbol = :new WHERE o.symbol = :old AND o.{t.when} < :when{clash}"
                ),
                args,
            )
            dropped = await session.execute(
                text(f"DELETE FROM {t.name} WHERE symbol = :old AND {t.when} < :when"), args
            )
            n += (moved.rowcount or 0) + (dropped.rowcount or 0)
            if moved.rowcount:
                present[t.name].add(c.new)  # a later change may rename it again (A -> B -> C)
        if n:
            done[f"{c.old}->{c.new}"] = n
    return done


__all__ = ["TABLES", "Change", "apply_symbol_changes", "changes"]
