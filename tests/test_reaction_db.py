"""Reaction and regime read paths against the local Postgres (skipped when it is not reachable).

Candles and the cluster are dated 2001 and use test symbols, so they never meet recorded data.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

from sqlalchemy import delete

from app.core.config import load_config
from app.db.models import Candle, EventCluster, EventClusterVersion
from app.ingest.calendar import TradingCalendar
from app.intel.regime import regime_as_of
from app.reaction.service import reaction_as_of
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_reaction import DAYS, EVENT_DAY, IST, PUB, B, day_bars, event_day, history, zigzag

SYM, IDX = "TEST_RXN", "NIFTY"
SHIFT = DAYS[0].replace(year=2001) - DAYS[0]  # the same weekdays pattern, 25 years back


def rows(sym: str, bars, interval: str = "5m") -> list[Candle]:
    return [Candle(symbol=sym, interval=interval, ts=b.ts + SHIFT, o=b.o, h=b.h, l=b.l, c=b.c,
                   volume=b.volume, oi=None, source="test") for b in bars]  # fmt: skip


async def _cleanup(sm, cid=None):
    async with sm.begin() as s:
        await s.execute(
            delete(Candle).where(Candle.symbol.in_([SYM, IDX]), Candle.ts < datetime(2002, 1, 1, tzinfo=UTC))
        )
        if cid is not None:
            await s.execute(delete(EventClusterVersion).where(EventClusterVersion.cluster_id == cid))
            await s.execute(delete(EventCluster).where(EventCluster.id == cid))  # fmt: skip


async def test_reaction_and_regime_point_in_time(sessions):  # noqa: F811
    cfg = load_config(ROOT / "config" / "tradepilot.yaml").config
    pub = PUB + SHIFT
    stock = history() + event_day([100.2, 100.4, 100.6, 100.8, 101.0, 101.2])
    nifty = history(True) + day_bars(EVENT_DAY, zigzag(15, 20000.0))
    daily = [B(datetime.combine(d, time.min, IST), 100, 101, 99, 100, 75000) for d in DAYS[:-1]]
    cid = None
    await _cleanup(sessions)
    try:
        async with sessions.begin() as s:
            s.add_all(rows(SYM, stock) + rows(IDX, nifty) + rows(SYM, daily, "1d"))
            avail = pub + timedelta(seconds=40)
            c = EventCluster(scope="stock", symbols=[SYM], first_seen=pub, first_available_at=avail,
                             last_item_at=pub, latest_version=1, has_primary=False)  # fmt: skip
            s.add(c)
            await s.flush()
            cid = c.id
            s.add(
                EventClusterVersion(
                    cluster_id=cid, version=1, available_at=avail, headline="test order win",
                    event_type="order_win", event_type_origin="rule", direction=1, materiality=0.7,
                    credibility_max=0.8, source_tier="exchange", source_count=1, item_count=1, item_ids=[],
                    evidence={"directions": {SYM: 1}}, trigger_item_id=0,
                )
            )  # fmt: skip
        cal = TradingCalendar()
        cal.load([])
        t = stock[-1].ts + SHIFT + timedelta(minutes=5, seconds=3)
        async with sessions() as s:
            _, [r] = await reaction_as_of(s, cfg, cal, cid, t)
            assert r.state == "confirming" and r.late and r.rvol == 3.0
            assert r.atr_daily is not None  # daily candles before the event day were read
            # one second before the last candle is usable, it is not seen
            _, [early] = await reaction_as_of(s, cfg, cal, cid, t - timedelta(seconds=2))
            assert early.price == 101.0
            assert await reaction_as_of(s, cfg, cal, cid, pub) is None  # not available yet
            reg = await regime_as_of(s, cfg, t)
            assert reg.adx is not None and reg.label in ("range", "trending")
    finally:
        await _cleanup(sessions, cid)
