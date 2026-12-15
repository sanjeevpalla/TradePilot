"""Price bands (veto 7): parsed from Kite quotes, stored when they change, read point in time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select

from app.db.models import PriceBand
from app.db.repos import market as market_repo
from app.ingest.market_data import parse_bands
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

DAY0 = datetime(2001, 4, 5, 18, 30, tzinfo=UTC)  # 00:00 IST on 6 April
T = DAY0 + timedelta(hours=9)  # 09:00 IST
A, B = "TEST_BAND_A", "TEST_BAND_B"


def test_parse_bands_from_kite_quotes():
    quotes = {
        "NSE:RELIANCE": {"lower_circuit_limit": 1143.9, "upper_circuit_limit": 1398.1, "last_price": 1271.0},
        "NSE:NOBAND": {"lower_circuit_limit": 0, "upper_circuit_limit": 0},
        "NSE:ODD": {"last_price": 10.0},
    }
    assert parse_bands(quotes) == {"RELIANCE": (1143.9, 1398.1)}


async def test_bands_stored_on_change_and_read_point_in_time(sessions):  # noqa: F811
    async with sessions.begin() as s:
        await s.execute(delete(PriceBand).where(PriceBand.symbol.in_([A, B])))
    try:
        async with sessions.begin() as s:
            # yesterday's band does not count today
            s.add(PriceBand(symbol=A, ts=DAY0 - timedelta(hours=10), lower=1.0, upper=2.0))
        async with sessions.begin() as s:
            assert await market_repo.save_bands(s, {A: (90.0, 110.0), B: (45.0, 55.0)}, T, DAY0) == 2
        async with sessions.begin() as s:  # 5 minutes on: unchanged, nothing stored
            assert (
                await market_repo.save_bands(
                    s, {A: (90.0, 110.0), B: (45.0, 55.0)}, T + timedelta(minutes=5), DAY0
                )
                == 0
            )
        async with sessions.begin() as s:  # A's dynamic band widened at 11:00
            assert (
                await market_repo.save_bands(
                    s, {A: (85.0, 115.0), B: (45.0, 55.0)}, T + timedelta(hours=2), DAY0
                )
                == 1
            )
        async with sessions() as s:
            n = await s.scalar(
                select(func.count()).select_from(PriceBand).where(PriceBand.symbol.in_([A, B]))
            )
            assert n == 4
            at_10 = await market_repo.bands_as_of(s, [A, B], T + timedelta(hours=1), DAY0)
            assert at_10 == {A: (90.0, 110.0), B: (45.0, 55.0)}
            at_12 = await market_repo.bands_as_of(s, [A, B], T + timedelta(hours=3), DAY0)
            assert at_12[A] == (85.0, 115.0)
            assert await market_repo.bands_as_of(s, [A], T - timedelta(minutes=1), DAY0) == {}
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(PriceBand).where(PriceBand.symbol.in_([A, B])))
