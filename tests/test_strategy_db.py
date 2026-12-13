"""Pipeline run end to end against the local Postgres (skipped when it is not reachable).

A synthetic 2001 day: a graded stock cluster published at 10:00 IST, 5-minute candles for the stock and
Nifty, and a bullish market bias. Every row is removed afterwards.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import delete, select

from app.core.config import load_config
from app.db.models import (
    Candidate,
    Candle,
    EventCluster,
    EventClusterVersion,
    MarketBias,
    PipelineRun,
    TradeCard,
)
from app.ingest.calendar import TradingCalendar
from app.strategy.pipeline import run_pipeline
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_reaction import EVENT_DAY, IST, day_bars, history, zigzag
from tests.test_reaction_db import SHIFT, rows

SYM = "TEST_STRAT"
DAY = EVENT_DAY + SHIFT


def rising(n: int) -> list[float]:
    """Up 0.30, down 0.15, ...: RSI about 67, price above VWAP, EMA9 above EMA21."""
    out, px = [], 100.0
    for i in range(n):
        px += 0.30 if i % 2 == 0 else -0.15
        out.append(round(px, 2))
    return out


async def _cleanup(sm, cid=None):
    async with sm.begin() as s:
        runs = select(PipelineRun.id).where(PipelineRun.trading_day < date(2002, 1, 1))
        cands = select(Candidate.id).where(Candidate.run_id.in_(runs))
        await s.execute(delete(TradeCard).where(TradeCard.candidate_id.in_(cands)))
        await s.execute(delete(PipelineRun).where(PipelineRun.trading_day < date(2002, 1, 1)))
        old = datetime(2002, 1, 1, tzinfo=UTC)
        await s.execute(delete(Candle).where(Candle.symbol.in_([SYM, "NIFTY"]), Candle.ts < old))
        await s.execute(delete(MarketBias).where(MarketBias.trading_day < date(2002, 1, 1)))
        if cid is not None:
            await s.execute(delete(EventClusterVersion).where(EventClusterVersion.cluster_id == cid))
            await s.execute(delete(EventCluster).where(EventCluster.id == cid))


async def test_pipeline_run_stores_candidates_and_a_card(sessions):  # noqa: F811
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    cfg = loaded.config
    pub = datetime.combine(DAY, time(10, 0), IST)
    t = datetime.combine(DAY, time(10, 30, 5), IST)
    stock = history() + day_bars(EVENT_DAY, rising(15), [1000] * 9 + [3000] * 6)
    nifty = history(True) + day_bars(EVENT_DAY, zigzag(15, 20000.0))
    cid = None
    await _cleanup(sessions)
    try:
        async with sessions.begin() as s:
            s.add_all(rows(SYM, stock) + rows("NIFTY", nifty))
            s.add(
                MarketBias(
                    ts=datetime.combine(DAY, time(8, 45), IST),
                    trading_day=DAY,
                    trigger="scheduled 08:45",
                    score=0.5,
                    label="bullish",
                    risk_off=False,
                    risk_off_reasons=[],
                    inputs={},
                    missing=[],
                    geo=None,
                    geo_available=False,
                    config_version=loaded.version,
                )
            )
            avail = pub + timedelta(seconds=40)
            c = EventCluster(
                scope="stock",
                symbols=[SYM],
                first_seen=pub,
                first_available_at=avail,
                last_item_at=pub,
                latest_version=1,
                has_primary=True,
            )
            s.add(c)
            await s.flush()
            cid = c.id
            s.add(
                EventClusterVersion(
                    cluster_id=cid,
                    version=1,
                    available_at=avail,
                    headline="TEST_STRAT wins Rs 900 crore order",
                    event_type="order_win",
                    event_type_origin="rule",
                    direction=1,
                    materiality=0.9,
                    novelty=1.0,
                    credibility_max=1.0,
                    source_tier="exchange",
                    source_count=1,
                    item_count=1,
                    item_ids=[],
                    evidence={"directions": {SYM: 1}},
                    evidence_grade="A",
                    trigger_item_id=0,
                    stage="research",
                )
            )
        cal = TradingCalendar()
        cal.load([])
        run = await run_pipeline(sessions, cfg, loaded.version, cal, t, "replay")
        assert run.status == "done", run.error
        assert run.bias_label == "bullish" and run.candidates >= 1
        async with sessions() as s:
            cand = (
                await s.scalars(select(Candidate).where(Candidate.run_id == run.id, Candidate.symbol == SYM))
            ).one()
            assert cand.s > 0.3 and cand.t is not None and cand.evidence_grade == "A"
            assert cand.reaction is not None and cand.reaction["state"] in (
                "confirming",
                "unreacted",
                "priced_in",
            )
            assert cand.technicals["vwap"] < cand.price
            assert cand.selected, cand.reason
            if cand.selected:
                card = (await s.scalars(select(TradeCard).where(TradeCard.candidate_id == cand.id))).one()
                assert card.direction == 1 and card.qty > 0 and card.sl < card.entry_low < card.tp1 < card.tp2
                assert card.valid_until == t + timedelta(minutes=45)
                assert len(cand.veto_results) == 11
                assert card.why_source == "template" and "S +0.49" in card.why
        # a second run at the same time sees the card and does not issue another one for the stock
        again = await run_pipeline(sessions, cfg, loaded.version, cal, t + timedelta(minutes=5), "replay")
        assert again.status == "done" and again.cards == 0
    finally:
        await _cleanup(sessions, cid)
