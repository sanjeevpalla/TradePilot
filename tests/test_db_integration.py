"""Runs against the local Postgres from docker compose; skipped when it is not reachable."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, update

from app.core.config import Settings
from app.db.models import NewsItem
from app.db.repos import news as news_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest.types import RawItem
from tests.conftest import FETCHED_AT


@pytest.fixture
async def sessions():
    engine = make_engine(Settings().database_url)
    try:
        async with engine.connect():
            pass
    except Exception:
        await engine.dispose()
        pytest.skip("Postgres not reachable")
    yield make_sessionmaker(engine)
    await engine.dispose()


def item(source: str, uid: str, minutes: int) -> RawItem:
    t = FETCHED_AT + timedelta(minutes=minutes)
    return RawItem(
        source=source, source_type="filing", source_uid=uid, headline=f"Item {uid}",
        published_at=t, fetched_at=t, ts_quality="exchange_exact", symbol="TESTSYM", raw={"uid": uid},
    )  # fmt: skip


async def test_insert_is_idempotent_and_reads_are_point_in_time(sessions):
    source = f"test_{uuid.uuid4().hex[:8]}"
    past, future = item(source, "a", 0), item(source, "b", 60)
    try:
        async with sessions.begin() as s:
            assert len(await news_repo.insert_new(s, [past, future])) == 2
        async with sessions.begin() as s:
            assert await news_repo.insert_new(s, [past, future]) == []  # already recorded

        # Unprocessed items (available_at NULL) are never visible to a decision.
        async with sessions() as s:
            assert [n for n in await news_repo.available_news(s, FETCHED_AT + timedelta(days=1))
                    if n.source == source] == []  # fmt: skip

        # Mark both processed: available 30 s after fetch.
        async with sessions.begin() as s:
            await s.execute(
                update(NewsItem)
                .where(NewsItem.source == source)
                .values(processed_at=NewsItem.fetched_at + timedelta(seconds=30),
                        available_at=NewsItem.fetched_at + timedelta(seconds=30))
            )  # fmt: skip

        # A decision at +10 min sees the past item only; the planted future item must not leak.
        async with sessions() as s:
            visible = await news_repo.available_news(s, FETCHED_AT + timedelta(minutes=10))
            seen = [n.source_uid for n in visible if n.source == source]
        assert seen == ["a"]
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(NewsItem).where(NewsItem.source == source))


async def test_candles_universe_and_sessions(sessions):
    from datetime import UTC, date, datetime

    from cryptography.fernet import Fernet

    from app.db.models import BrokerSession, Candle, Universe
    from app.db.repos import market as market_repo
    from app.ingest.candles import Bar
    from app.ingest.sessions import SessionStore, TokenCipher

    sym = f"T{uuid.uuid4().hex[:8].upper()}"
    t0 = datetime(2026, 12, 14, 3, 45, tzinfo=UTC)  # 09:15 IST
    bars = [Bar(sym, "1m", t0 + timedelta(minutes=i), 100 + i, 101 + i, 99 + i, 100 + i, 10, None, "kite")
            for i in range(3)]  # fmt: skip
    broker = f"test_{uuid.uuid4().hex[:6]}"
    try:
        async with sessions.begin() as s:
            assert await market_repo.upsert_candles(s, bars, overwrite=False) == 3
            fixed = Bar(sym, "1m", t0, 1, 1, 1, 1, 1, None, "kite")
            assert await market_repo.upsert_candles(s, [fixed], overwrite=False) == 0  # gap-fill keeps
        async with sessions.begin() as s:
            await market_repo.upsert_candles(s, [fixed], overwrite=True)  # EOD reconcile replaces

        async with sessions() as s:
            # 09:17:01 + 2 s delay: the 09:15 and 09:16 bars have closed, the 09:17 bar has not.
            got = await market_repo.candles_as_of(s, sym, "1m", t0 + timedelta(minutes=2, seconds=2), 10, 2)
            assert [c.ts for c in got] == [t0, t0 + timedelta(minutes=1)]
            assert got[0].c == 1  # overwritten

            await s.execute(delete(Universe).where(Universe.symbol == sym))
            await market_repo.replace_universe(
                s,
                date(2000, 1, 3),
                [{"date": date(2000, 1, 3), "symbol": sym}],  # past date: never real data
            )
            await s.commit()
            assert sym in [u.symbol for u in await market_repo.universe_as_of(s, date(2000, 1, 5))]

        store = SessionStore(sessions, TokenCipher(Fernet.generate_key().decode()))
        now = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
        await store.save(broker, "tok-123", "AB1234", now)
        loaded = await store.load(broker, now + timedelta(hours=10))
        assert loaded.access_token == "tok-123" and loaded.user_id == "AB1234"
        assert await store.load(broker, now + timedelta(days=2)) is None  # expired at 06:00 IST
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(Candle).where(Candle.symbol == sym))
            await s.execute(delete(Universe).where(Universe.symbol == sym))
            await s.execute(delete(BrokerSession).where(BrokerSession.broker == broker))


async def test_dataset_upserts_and_universe_flags(sessions):
    from datetime import date

    from app.db import models as m
    from app.db.repos import datasets as ds_repo
    from app.db.repos import market as market_repo

    day, prev = date(2000, 1, 4), date(2000, 1, 3)  # past dates: never real data
    sym, inst = f"TST{uuid.uuid4().hex[:6].upper()}", f"TEST_{uuid.uuid4().hex[:6].upper()}"
    try:
        async with sessions.begin() as s:
            row = {
                "instrument": inst,
                "ts": FETCHED_AT,
                "value": 1.0,
                "change_pct": None,
                "source": "t",
                "fetched_at": FETCHED_AT,
                "meta": None,
            }
            await ds_repo.upsert(s, m.MacroSnapshot, [row], ["instrument", "ts"], overwrite=False)
            # A revised value must not replace the one first seen (no back-dated revisions).
            later = {**row, "value": 2.0, "fetched_at": FETCHED_AT + timedelta(days=1)}
            await ds_repo.upsert(s, m.MacroSnapshot, [later], ["instrument", "ts"], overwrite=False)
            assert await ds_repo.macro_last_ts(s, inst) == FETCHED_AT

            await market_repo.replace_universe(s, day, [{"date": day, "symbol": sym}])
            await ds_repo.upsert(
                s, m.FoBan, [{"date": day, "symbol": sym, "fetched_at": FETCHED_AT}], ["date", "symbol"]
            )
            await ds_repo.upsert(
                s,
                m.Mwpl,
                [
                    {
                        "date": prev,
                        "symbol": sym,
                        "mwpl": 100,
                        "open_interest": 90,
                        "fut_eq_oi": 96.0,
                        "mwpl_pct": 96.0,
                        "limit_next_day": "No Fresh Positions",
                        "fetched_at": FETCHED_AT,
                    }
                ],
                ["date", "symbol"],
            )
            await ds_repo.upsert(
                s,
                m.Surveillance,
                [
                    {
                        "date": prev,
                        "symbol": sym,
                        "list": "ASM-ST",
                        "code": "STASM - I (11)",
                        "stage": "ASM-ST Stage I",
                        "description": None,
                        "fetched_at": FETCHED_AT,
                    }
                ],
                ["date", "symbol", "list", "code"],
            )
            assert await ds_repo.apply_universe_flags(s, day) >= 1
        async with sessions() as s:
            (u,) = [u for u in await market_repo.universe_as_of(s, day) if u.symbol == sym]
            assert (u.in_ban, u.mwpl_pct, u.asm_stage, u.gsm_stage) == (True, 96.0, "ASM-ST Stage I", None)
            stored = await s.get(m.MacroSnapshot, (inst, FETCHED_AT))
            assert stored is not None and stored.value == 1.0
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(m.MacroSnapshot).where(m.MacroSnapshot.instrument == inst))
            for model in (m.FoBan, m.Mwpl, m.Surveillance):
                await s.execute(delete(model).where(model.symbol == sym))
            from app.db.models import Universe

            await s.execute(delete(Universe).where(Universe.symbol == sym))


async def test_recovery_queries(sessions):
    """Run log downtimes, catch-up dedup keys, snapshot times and daily-candle counts (rolled back)."""
    from datetime import UTC, datetime

    from app.db import models as m
    from app.db.repos import datasets as ds_repo
    from app.db.repos import market as market_repo
    from app.db.repos import ops
    from app.ingest.candles import Bar, ist_midnight

    t0 = datetime(2100, 1, 1, tzinfo=UTC)  # newer than any real run, so it is the latest
    async with sessions() as s:
        a = await ops.start_run(s, t0)
        await ops.beat(s, a, t0 + timedelta(hours=1))  # then power cut
        b = await ops.start_run(s, t0 + timedelta(hours=3))
        await ops.beat(s, b, t0 + timedelta(hours=4), clean=True)  # then restart
        await ops.start_run(s, t0 + timedelta(hours=4, seconds=30))
        gaps = await ops.downtimes(s)
        assert [(g.start, g.end, g.clean_stop) for g in gaps[:1]] == [
            (t0 + timedelta(hours=1), t0 + timedelta(hours=3), False)
        ]  # the 30 s restart is not downtime
        assert (await ops.current_run(s)).started_at == t0 + timedelta(hours=4, seconds=30)

        src = f"test_{uuid.uuid4().hex[:8]}"
        await news_repo.insert_new(s, [item(src, "https://x/a", 0)])
        urls, hashes = await news_repo.recent_keys(s, src, FETCHED_AT - timedelta(hours=1))
        assert "https://x/a" in urls and len(hashes) == 1

        day = datetime(2000, 1, 4, 4, 0, tzinfo=UTC)
        await ds_repo.upsert(
            s,
            m.OiSnapshot,
            [{"symbol": "TESTSYM", "expiry": day.date(), "strike": 100.0, "ts": day, "fetched_at": day}],
            ["symbol", "expiry", "strike", "ts"],
        )
        assert await ds_repo.oi_snapshot_times(
            s, "TESTSYM", day - timedelta(hours=1), day + timedelta(hours=1)
        ) == [day]
        bars = [
            Bar("TESTSYM", "1d", ist_midnight(day.date()), 1, 1, 1, 1, 10, None, "kite"),
            Bar("TESTSYM", "1m", day, 1, 1, 1, 2.5, 10, None, "kite"),
        ]
        await market_repo.upsert_candles(s, bars, overwrite=False)
        assert await market_repo.daily_candle_count(s, ist_midnight(day.date()), ["TESTSYM", "NOPE"]) == 1
        assert await market_repo.closes_between(s, "TESTSYM", day, day + timedelta(minutes=1)) == [(day, 2.5)]
        await s.rollback()


async def test_news_list_is_latest_published_first_with_paging(sessions):
    """Items recovered late (stored after newer ones) still sort by when they were published."""
    source = f"test_{uuid.uuid4().hex[:8]}"
    # Stored in this order: id order differs from publication order.
    order = [
        ("late_recovered_old", -120),
        ("newest", 30),
        ("middle", 0),
        ("same_time_a", 10),
        ("same_time_b", 10),
    ]
    rows = [
        RawItem(source=source, source_type="news", source_uid=uid, headline=uid,
                published_at=FETCHED_AT + timedelta(minutes=m), fetched_at=FETCHED_AT + timedelta(hours=1),
                ts_quality="feed", raw={})
        for uid, m in order
    ]  # fmt: skip
    try:
        async with sessions.begin() as s:
            await news_repo.insert_new(s, rows)
        async with sessions() as s:
            first = await news_repo.list_news(s, source=source, limit=3)
            rest = await news_repo.list_news(s, source=source, before_id=first[-1].id, limit=3)
        got = [n.headline for n in first + rest]
        # Same publication time: the one stored later comes first.
        assert got == ["newest", "same_time_b", "same_time_a", "middle", "late_recovered_old"]
        # Linked only: what the gatekeeper kept; dropped and not yet processed items are left out.
        kinds = {"newest": "new", "middle": "dropped", "same_time_a": "exact"}
        async with sessions.begin() as s:
            for n in first + rest:
                if n.headline in kinds:
                    await s.execute(
                        update(NewsItem).where(NewsItem.id == n.id).values(dedup_kind=kinds[n.headline])
                    )
        async with sessions() as s:
            linked = await news_repo.list_news(s, source=source, linked=True)
        assert [n.headline for n in linked] == ["newest", "same_time_a"]
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(NewsItem).where(NewsItem.source == source))
