"""Global Analyst against the local Postgres (skipped when it is not reachable).

Macro observations are dated 2001 so they never meet recorded data; every row is removed afterwards.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete

from app.core.config import load_config
from app.db.models import MacroSnapshot, MarketBias
from app.db.repos import intel as repo
from app.intel.global_analyst import run_bias
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

T = datetime(2001, 3, 5, 3, 15, tzinfo=UTC)  # 08:45 IST, a Monday
DAY = date(2001, 3, 5)


def snap(inst: str, value: float, change: float | None, ts: datetime, fetched: datetime, meta=None):
    return MacroSnapshot(instrument=inst, ts=ts, value=value, change_pct=change, source="test",
                         fetched_at=fetched, meta=meta)  # fmt: skip


async def _cleanup(sm):
    async with sm.begin() as s:
        await s.execute(delete(MacroSnapshot).where(MacroSnapshot.ts < datetime(2002, 1, 1, tzinfo=UTC)))
        await s.execute(delete(MarketBias).where(MarketBias.trading_day < date(2002, 1, 1)))


async def test_run_bias_reads_point_in_time(sessions):  # noqa: F811
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    early = T - timedelta(hours=2)
    await _cleanup(sessions)
    try:
        async with sessions.begin() as s:
            s.add_all([
                snap("SP500_FUT", 5000, 0.9, early, early),
                snap("NASDAQ_FUT", 18000, 0.7, early, early),
                snap("NIFTY_SPOT", 20000, 0.2, T - timedelta(hours=17), T - timedelta(hours=17)),
                snap("GIFT_NIFTY", 20100, 0.3, early, early),  # +0.5% premium
                snap("FII_NET_CR", -2000, None, T - timedelta(hours=20), T - timedelta(hours=20)),
                # observed before T but fetched after: must not be seen
                snap("BRENT", 80, 3.0, early, T + timedelta(minutes=5)),
            ])  # fmt: skip

        row = await run_bias(sessions, loaded.config, loaded.version, None, T, "scheduled 08:45")
        assert row.trading_day == DAY
        assert row.inputs["us_futures"]["score"] == 1 and row.inputs["us_futures"]["value"] == 0.8
        assert row.inputs["gift_premium"]["score"] == 1
        assert row.inputs["gift_premium"]["nifty_source"] == "yahoo"
        assert row.inputs["fii_flow"]["score"] == -1
        assert "brent" in row.missing and "india_vix" in row.missing
        assert row.score == 0.35 and row.label == "bullish"
        assert row.geo_available and row.geo["severity"] == "none"  # no macro news in 2001

        later = T + timedelta(hours=2)
        async with sessions.begin() as s:
            s.add(snap("INDIAVIX", 15, 11.0, later - timedelta(minutes=5), later - timedelta(minutes=5)))
        row2 = await run_bias(sessions, loaded.config, loaded.version, None, later, "scheduled 11:00")
        assert row2.label == "risk_off" and row2.risk_off_reasons == ["India VIX up 11.0%"]

        async with sessions() as s:
            assert (await repo.bias_as_of(s, DAY, T + timedelta(minutes=1))).id == row.id
            assert (await repo.bias_as_of(s, DAY, later)).id == row2.id
            assert [r.trigger for r in await repo.bias_runs(s, DAY)] == ["scheduled 08:45", "scheduled 11:00"]
    finally:
        await _cleanup(sessions)
