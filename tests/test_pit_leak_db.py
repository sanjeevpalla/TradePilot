"""Point-in-time leak test (HLD §5.1.6): a replay with planted future data must not change any score.

The synthetic 2001 day is replayed twice. Before the second replay, data of every kind the pipeline reads is
planted, all of it available only from 11:00: a revision of the day's news cluster that flips its direction,
old news (published 09:20) that arrived late, 5-minute candles, a risk-off market bias, results due today,
a narrow price band and a failed LLM call. Every candidate and run before 11:00 must be identical in both
replays; after 11:00 the planted data must show up (so the test cannot pass by reading nothing).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from sqlalchemy import delete, select, update

from app.core.config import load_config
from app.db.models import (
    Candidate,
    Candle,
    CorporateEvent,
    EventCluster,
    EventClusterVersion,
    LlmCall,
    MarketBias,
    PipelineRun,
    PriceBand,
)
from app.db.repos import metrics as metrics_repo
from app.ingest.calendar import TradingCalendar
from app.replay.engine import run_replay
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_reaction import IST
from tests.test_strategy_db import DAY, SYM, _cleanup, seed

PLANT = datetime.combine(DAY, time(11, 0), IST)
TASK = "test_pit_leak"


def _version(cid: int, version: int, at: datetime, headline: str) -> EventClusterVersion:
    return EventClusterVersion(
        cluster_id=cid, version=version, available_at=at, headline=headline, event_type="litigation",
        event_type_origin="rule", direction=-1, materiality=1.0, novelty=1.0, credibility_max=1.0,
        source_tier="exchange", source_count=3, item_count=1, item_ids=[], evidence={"directions": {SYM: -1}},
        evidence_grade="A", trigger_item_id=0, stage="research",
    )  # fmt: skip


async def plant(sessions, cid: int, version: str) -> int:  # noqa: F811
    """Future data of every kind; returns the late cluster's id."""
    async with sessions.begin() as s:
        # 1. A later revision of the day's cluster: same story, direction flipped
        s.add(_version(cid, 2, PLANT, "TEST_STRAT order cancelled"))
        await s.execute(update(EventCluster).where(EventCluster.id == cid).values(latest_version=2))
        # 2. Old news that arrived late: published 09:20, available only at 11:00
        late = EventCluster(scope="stock", symbols=[SYM], first_seen=PLANT - timedelta(minutes=100),
                            first_available_at=PLANT, last_item_at=PLANT, latest_version=1,
                            has_primary=True)  # fmt: skip
        s.add(late)
        await s.flush()
        s.add(_version(late.id, 1, PLANT, "TEST_STRAT faces fraud probe"))
        # 3. Candles from 11:00: a crash in the stock, Nifty down
        for i in range(12):
            ts = PLANT + timedelta(minutes=5 * i)
            for sym, px in ((SYM, 80.0 - i), ("NIFTY", 19000.0 - 50 * i)):
                s.add(Candle(symbol=sym, interval="5m", ts=ts, o=px, h=px + 0.5, l=px - 1, c=px - 0.5,
                             volume=50_000, oi=None, source="test"))  # fmt: skip
        # 4. A risk-off market bias at 11:00
        s.add(MarketBias(ts=PLANT, trading_day=DAY, trigger="test leak", score=-0.9, label="risk_off",
                         risk_off=True, risk_off_reasons=["planted"], inputs={}, missing=[], geo=None,
                         geo_available=False, config_version=version))  # fmt: skip
        # 5. Results due today, first known at 11:00 (veto 5)
        s.add(CorporateEvent(symbol=SYM, event_type="results", event_date=DAY, purpose="Financial Results",
                             description=None, source="test", first_seen_at=PLANT))  # fmt: skip
        # 6. A price band right at the price, from 11:00 (veto 7)
        s.add(PriceBand(symbol=SYM, ts=PLANT, lower=99.0, upper=101.0))
        # 7. A failed LLM call at 11:00 (conviction cap)
        s.add(LlmCall(task=TASK, model="m", prompt_version="v1", input_hash="0" * 64, input={}, output=None,
                      status="error", error="planted", ts=PLANT))  # fmt: skip
    return late.id


async def unplant(sessions, late_id: int | None) -> None:  # noqa: F811
    async with sessions.begin() as s:
        if late_id is not None:
            await s.execute(delete(EventClusterVersion).where(EventClusterVersion.cluster_id == late_id))
            await s.execute(delete(EventCluster).where(EventCluster.id == late_id))
        await s.execute(delete(CorporateEvent).where(CorporateEvent.symbol == SYM))
        await s.execute(delete(PriceBand).where(PriceBand.symbol == SYM))
        await s.execute(delete(LlmCall).where(LlmCall.task == TASK))


async def replay(sessions, cfg, version: str, cal) -> dict:  # noqa: F811
    """Each candidate's scores and each run's market state, keyed by time."""
    async with sessions.begin() as s:
        rp = await metrics_repo.add_replay(s, start_day=DAY, end_day=DAY, config_version=version,
                                           note="pit leak test", status="queued")  # fmt: skip
        rid = rp.id
    assert await run_replay(sessions, cfg, version, cal, rid, lambda: PLANT.replace(hour=18)) == "done"
    async with sessions() as s:
        q = select(Candidate, PipelineRun.trigger).join(PipelineRun, PipelineRun.id == Candidate.run_id)
        rows = (await s.execute(q.where(Candidate.replay_id == rid))).all()
        runs = (await s.scalars(select(PipelineRun).where(PipelineRun.replay_id == rid))).all()
    out = {}
    for c, trig in rows:
        out[(c.ts, c.symbol, trig)] = (
            c.s, c.s_raw, c.t, c.score, c.status, c.reason, c.conviction, c.rank,
            c.cluster_id, c.cluster_version, c.evidence_grade, c.veto_results,
        )  # fmt: skip
    # the run's market state too (bias, regime, conviction cap ...): not every input shows in a candidate
    for r in runs:
        out[(r.ts, "run", r.trigger)] = (
            r.bias_label, r.regime, r.event_day, r.market, r.status, r.candidates, r.cards,
        )  # fmt: skip
    return out


async def test_planted_future_data_changes_no_earlier_score(sessions):  # noqa: F811
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    cal = TradingCalendar()
    cal.load([])
    cid = late_id = None
    await _cleanup(sessions)
    try:
        cid = await seed(sessions, loaded)
        async with sessions.begin() as s:  # geo checked, so the conviction cap reads the LLM's health
            await s.execute(
                update(MarketBias).where(MarketBias.trading_day == DAY).values(geo_available=True)
            )
        before = await replay(sessions, loaded.config, loaded.version, cal)
        late_id = await plant(sessions, cid, loaded.version)
        after = await replay(sessions, loaded.config, loaded.version, cal)

        early = {k: v for k, v in before.items() if k[0] < PLANT}
        assert sum(1 for k in early if k[1] == SYM) >= 10  # the day's news was scored before 11:00
        assert any(v[0] > 0 for k, v in early.items() if k[1] == SYM)
        assert {k: v for k, v in after.items() if k[0] < PLANT} == early

        # Not vacuous: from 11:00 the planted data is read
        later = [(before[k], after[k]) for k in before if k in after and k[0] >= PLANT and k[1] == SYM]
        assert later
        assert all(b[0] > 0 > a[0] for b, a in later)  # the flipped revision and the late news turn S
        assert any(a[4] != b[4] or a[5] != b[5] for b, a in later)  # and the result changes
        assert any(k[0] == PLANT + timedelta(seconds=1) and k[2] == "new_cluster" for k in after)
    finally:
        await unplant(sessions, late_id)
        await _cleanup(sessions, cid)
