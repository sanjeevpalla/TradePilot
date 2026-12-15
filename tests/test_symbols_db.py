"""NSE symbol changes applied to the market-history tables (``repos.symbols``)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import delete, select

from app.db.models import Candle, EqBhavcopy, Mwpl
from app.db.repos.symbols import Change, apply_symbol_changes
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

A, B, C = "TSTSYM_A", "TSTSYM_B", "TSTSYM_C"
T = datetime(2001, 5, 7, 4, 0, tzinfo=UTC)  # 09:30 IST


def bhav(sym: str, d: date) -> EqBhavcopy:
    return EqBhavcopy(date=d, symbol=sym, series="EQ", close=100.0, fetched_at=T)


async def _cleanup(sm):
    async with sm.begin() as s:
        for model in (EqBhavcopy, Mwpl):
            await s.execute(delete(model).where(model.symbol.in_([A, B, C])))
        await s.execute(delete(Candle).where(Candle.symbol.in_([A, B, C])))


async def test_symbol_changes_rename_history_before_the_effective_date(sessions):  # noqa: F811
    await _cleanup(sessions)
    try:
        async with sessions.begin() as s:
            s.add_all([
                bhav(A, date(2001, 5, 2)), bhav(A, date(2001, 5, 3)),  # before A -> B: renamed
                bhav(A, date(2001, 5, 9)),  # from the effective date on: another company's A, untouched
                bhav(B, date(2001, 5, 3)),  # already under the new name (Kite by token): wins, old dropped
                Mwpl(date=date(2001, 5, 2), symbol=A, mwpl=10, open_interest=5, fut_eq_oi=5.0, mwpl_pct=50.0,
                     fetched_at=T),
                Candle(symbol=A, interval="1m", ts=datetime(2001, 5, 3, 4, 0, tzinfo=UTC), o=1, h=1, l=1, c=1,
                       volume=1, oi=None, source="test"),
                # 15:29 IST on the day before the change (09:59 UTC on 6 May): before it, renamed
                Candle(symbol=A, interval="1m", ts=datetime(2001, 5, 6, 9, 59, tzinfo=UTC), o=1, h=1, l=1,
                       c=1, volume=1, oi=None, source="test"),
            ])  # fmt: skip
        chain = [Change(A, B, date(2001, 5, 7)), Change(B, C, date(2001, 5, 8))]
        async with sessions.begin() as s:
            done = await apply_symbol_changes(s, chain)
        assert done == {f"{A}->{B}": 5, f"{B}->{C}": 5}
        async with sessions() as s:
            rows = (await s.execute(select(EqBhavcopy.symbol, EqBhavcopy.date).where(
                EqBhavcopy.symbol.in_([A, B, C])).order_by(EqBhavcopy.date))).all()  # fmt: skip
            assert [tuple(r) for r in rows] == [
                (C, date(2001, 5, 2)),
                (C, date(2001, 5, 3)),
                (A, date(2001, 5, 9)),
            ]
            assert (await s.scalars(select(Mwpl.symbol).where(Mwpl.symbol.in_([A, B, C])))).all() == [C]
            candles = (await s.scalars(select(Candle.symbol).where(Candle.symbol.in_([A, B, C])))).all()
            assert sorted(candles) == [C, C]
        async with sessions.begin() as s:  # idempotent
            assert await apply_symbol_changes(s, chain) == {}
    finally:
        await _cleanup(sessions)
