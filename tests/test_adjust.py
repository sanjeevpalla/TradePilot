"""Reference data (milestone 13): split / bonus back-adjustment on read, 30-session ADV."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from sqlalchemy import delete

from app.db.models import Candle, CorporateAction, EqBhavcopy
from app.db.repos import datasets as datasets_repo
from app.db.repos import market as market_repo
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_reaction import IST

EX = date(2001, 3, 7)
SYMS = ("TEST_SPLIT_RAW", "TEST_SPLIT_ADJ")


def bar(sym: str, day: date, px: float, vol: int = 1000) -> Candle:
    return Candle(symbol=sym, interval="1d", ts=datetime.combine(day, time(0), IST), o=px, h=px * 1.01,
                  l=px * 0.99, c=px, volume=vol, oi=None, source="test")  # fmt: skip


def test_adjust_is_pure_and_divides_bars_before_the_ex_date():
    rows = [bar("X", EX - timedelta(days=1), 1000.0), bar("X", EX, 200.0)]
    out = market_repo.adjust(rows, [(EX, 5.0)])
    assert out[0].c == 200.0 and out[0].volume == 5000 and out[1] is rows[1]
    assert rows[0].c == 1000.0  # stored rows untouched
    assert market_repo.adjust(rows, []) == rows


async def _clean(sm):
    async with sm.begin() as s:
        await s.execute(delete(Candle).where(Candle.symbol.in_(SYMS)))
        await s.execute(delete(CorporateAction).where(CorporateAction.symbol.in_(SYMS)))
        await s.execute(delete(EqBhavcopy).where(EqBhavcopy.symbol.in_(SYMS)))


async def test_candles_are_adjusted_only_where_the_series_still_jumps(sessions):  # noqa: F811
    await _clean(sessions)
    market_repo._ADJ_CACHE.clear()
    try:
        async with sessions.begin() as s:
            for sym in SYMS:
                adjusted_already = sym == "TEST_SPLIT_ADJ"
                for i in range(5, 0, -1):
                    s.add(bar(sym, EX - timedelta(days=i), 200.0 if adjusted_already else 1000.0))
                s.add(bar(sym, EX, 202.0))
                s.add(CorporateAction(symbol=sym, ex_date=EX, record_date=EX, action_type="split",
                                      subject="Face Value Split From Rs 10 To Rs 2", ratio=None, amount=None,
                                      adjustment_factor=5.0, first_seen_at=datetime.combine(EX, time(8), IST),
                                      raw={}))  # fmt: skip
        t = datetime.combine(EX, time(15, 0), IST)
        async with sessions() as s:
            raw = await market_repo.candles_as_of(s, "TEST_SPLIT_RAW", "1d", t, 10, 0)
            assert [round(b.c) for b in raw] == [200] * 5 and raw[0].volume == 5000
            done = await market_repo.candles_as_of(s, "TEST_SPLIT_ADJ", "1d", t, 10, 0)
            assert [round(b.c) for b in done] == [200] * 5 and done[0].volume == 1000
            before = await market_repo.candles_as_of(s, "TEST_SPLIT_RAW", "1d", t - timedelta(days=1), 10, 0)
            assert round(before[-1].c) == 1000  # point in time: not ex yet
            assert await market_repo.ex_today_factors(s, list(SYMS), EX) == {SYMS[0]: 5.0, SYMS[1]: 5.0}
    finally:
        await _clean(sessions)
        market_repo._ADJ_CACHE.clear()


async def test_adv_from_bhavcopy_then_daily_candles(sessions):  # noqa: F811
    await _clean(sessions)
    try:
        async with sessions.begin() as s:
            for i in range(1, 7):
                d = EX - timedelta(days=i)
                s.add(EqBhavcopy(date=d, symbol=SYMS[0], series="EQ", turnover_lacs=20_000.0 + i,
                                 fetched_at=datetime.combine(d, time(18), IST)))  # fmt: skip
                s.add(bar(SYMS[1], d, 100.0, vol=2_000_000))  # Rs 20 crore a day
            s.add(EqBhavcopy(date=EX, symbol=SYMS[0], series="EQ", turnover_lacs=1.0,
                             fetched_at=datetime.combine(EX, time(18), IST)))  # fmt: skip
        async with sessions() as s:
            adv = await datasets_repo.adv_cr(s, list(SYMS), EX)
            assert abs(adv[SYMS[0]] - 200.035) < 1e-9  # the ex day itself is not known at its open
            assert round(adv[SYMS[1]], 2) == 20.0
            assert await datasets_repo.adv_cr(s, list(SYMS), EX, min_days=10) == {}
    finally:
        await _clean(sessions)
