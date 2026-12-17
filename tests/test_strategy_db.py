"""Pipeline run end to end against the local Postgres (skipped when it is not reachable).

A synthetic 2001 day: a graded stock cluster published at 10:00 IST, 5-minute candles for the stock and
Nifty, and a bullish market bias. Every row is removed afterwards.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import delete, select, update

from app.core.config import load_config
from app.db.models import (
    BrokerTrade,
    Candidate,
    Candle,
    CardEvent,
    CardReview,
    EventCluster,
    EventClusterVersion,
    Journal,
    MarketBias,
    PipelineRun,
    Replay,
    TradeCard,
)
from app.db.repos import delivery as repo_delivery
from app.db.repos import learning as learning_repo
from app.db.repos import strategy as strategy_repo
from app.delivery.deliver import Notifier, deliver_new_cards
from app.delivery.journal import sync_journal
from app.delivery.tracking import price_candidates, track_cards
from app.ingest.calendar import TradingCalendar
from app.learning.reviews import WIN_CAUSES
from app.learning.service import draft_reviews
from app.metrics import latency as lt
from app.metrics import latency_report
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
        await s.execute(delete(Replay).where(Replay.start_day < date(2002, 1, 1)))
        old = datetime(2002, 1, 1, tzinfo=UTC)
        await s.execute(delete(BrokerTrade).where(BrokerTrade.trading_day < date(2002, 1, 1)))
        await s.execute(delete(Candle).where(Candle.symbol.in_([SYM, "NIFTY"]), Candle.ts < old))
        await s.execute(delete(MarketBias).where(MarketBias.trading_day < date(2002, 1, 1)))
        if cid is not None:
            await s.execute(delete(EventClusterVersion).where(EventClusterVersion.cluster_id == cid))
            await s.execute(delete(EventCluster).where(EventCluster.id == cid))


async def seed(sessions, loaded) -> int:  # noqa: F811
    """The synthetic day: stock and Nifty candles, a bullish bias, a graded stock cluster at 10:00."""
    pub = datetime.combine(DAY, time(10, 0), IST)
    stock = history() + day_bars(EVENT_DAY, rising(15), [1000] * 9 + [3000] * 6)
    nifty = history(True) + day_bars(EVENT_DAY, zigzag(15, 20000.0))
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
    return cid


async def test_pipeline_run_stores_candidates_and_a_card(sessions):  # noqa: F811
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    cfg = loaded.config
    t = datetime.combine(DAY, time(10, 30, 5), IST)
    cid = None
    await _cleanup(sessions)
    try:
        cid = await seed(sessions, loaded)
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
                assert (
                    card.direction == 1
                    and card.qty > 0
                    and card.sl < card.entry_low < card.targets[0] <= card.targets[-1]
                )
                assert card.valid_until == t + timedelta(minutes=45)
                assert len(cand.veto_results) == 11
                assert card.why_source == "template" and "S +0.49" in card.why
        # a second run at the same time sees the card and does not issue another one for the stock
        again = await run_pipeline(sessions, cfg, loaded.version, cal, t + timedelta(minutes=5), "replay")
        assert again.status == "done" and again.cards == 0
        await _delivery(sessions, cfg, t)
    finally:
        await _cleanup(sessions, cid)


async def _delivery(sm, cfg, t):
    """Milestone 7 on the issued card: lifecycle on 1-minute candles, delivery, journal, counterfactuals."""
    # the plain fixed zone: the exact fills below are the tracker's; entry modes have their own tests
    ec = cfg.strategy.entry.model_copy(update={"mode": "fixed", "trend_guard": False, "confirm_fill": False})
    cfg = cfg.model_copy(update={"strategy": cfg.strategy.model_copy(update={"entry": ec})})
    async with sm() as s:
        c = (await s.scalars(select(TradeCard).where(TradeCard.symbol == SYM))).one()
    # the entry opens when the card's own 5-minute candle closes (strategy.plan.entry_after_candle_min)
    start = t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0) + timedelta(minutes=5)
    assert c.entry_from == start
    # realistic fills (M11): tradable after the assumed trader delay; here from the entry opening on
    assert c.tradable_from == t + timedelta(seconds=cfg.latency.assumed_trader_delay_s)
    async with sm.begin() as s:
        await s.execute(update(TradeCard).where(TradeCard.id == c.id).values(tradable_from=start))
    mid = (c.entry_low + c.entry_high) / 2
    tps, n = c.targets, len(c.targets)
    hl = [(c.entry_low, c.entry_high), (mid, tps[0] + 0.01), (tps[0], tps[-1] + 0.01)]
    hits = [f"tp{i}" for i in range(1, n + 1)]
    async with sm.begin() as s:
        s.add_all(
            Candle(symbol=SYM, interval="1m", ts=start + timedelta(minutes=i), o=(lo + hi) / 2, h=hi, l=lo,
                   c=(lo + hi) / 2, volume=100, oi=None, source="test")
            for i, (lo, hi) in enumerate(hl)
        )  # fmt: skip
    # one minute in: only the trigger is visible (point in time); paper trading takes it into the journal
    ch = await track_cards(sm, cfg, DAY, start + timedelta(minutes=1, seconds=3), auto_take=True)
    assert [x.status for x in ch] == ["triggered"]
    async with sm() as s:
        j = await s.get(Journal, c.id)
        assert j.taken and j.source == "paper" and j.entry_fill == c.entry_high and j.entry_qty == c.qty
        assert j.entry_fill_ts == start and j.exit_fill is None
        assert await strategy_repo.taken_count(s, DAY, start) == 1  # paper fills count for the card limit
    ch = await track_cards(sm, cfg, DAY, start + timedelta(minutes=4), auto_take=True)
    assert [x.status for x in ch] == [*hits, "target"]
    async with sm() as s:
        j = await s.get(Journal, c.id)
        c = await s.get(TradeCard, c.id)
        assert j.exit_reason == "target" and j.exit_qty == c.qty and j.r_multiple == c.theoretical_r
        assert j.pnl == pytest.approx(c.theoretical_r * c.r * c.qty, abs=0.01)
        assert j.exit_fill == pytest.approx(c.entry_high + c.theoretical_r * c.r, abs=1e-3)
        assert await repo_delivery.fill_delays(s) == []  # paper fills are not the trader's delay
    assert await track_cards(sm, cfg, DAY, start + timedelta(minutes=5)) == []  # final: nothing more
    async with sm() as s:
        c = await s.get(TradeCard, c.id)
        assert c.status == "target" and c.exit_price == tps[-1] and c.triggered_at == start
        assert c.targets_hit == n
        assert c.theoretical_r == pytest.approx(sum((x - c.entry_high) / c.r for x in tps) / n, abs=1e-3)
        evs = (await s.scalars(select(CardEvent.status).where(CardEvent.card_id == c.id))).all()
        assert sorted(evs) == sorted([*hits, "target", "triggered"])
    # delivery: no LLM, no Telegram: the template "Why" stays, the card is marked sent once
    sent = await deliver_new_cards(sm, cfg, None, Notifier(None, None), None, DAY, t)
    assert sent == [c.id]
    assert await deliver_new_cards(sm, cfg, None, Notifier(None, None), None, DAY, t) == []
    # latency chain (M11): news item -> cluster versions -> run -> card sent
    async with sm() as s:
        ch = next(x for x in await latency_report.chains(s, t - timedelta(days=1)) if x["card_id"] == c.id)
        sent_c = await s.get(TradeCard, c.id)
    # the seeded version has no news item behind it: no fetched_at, but its stage time is there
    assert "fetched_at" not in ch and (ch["clustered_at"] or ch["researched_at"]) and ch["sent_at"] >= t
    assert ch["run_done_at"] >= ch["run_started_at"] == t
    assert sent_c.tradable_from == sent_c.sent_at + timedelta(seconds=cfg.latency.assumed_trader_delay_s)
    rep = lt.stage_report([ch], cfg.latency)
    assert "pipeline" in {r["stage"] for r in rep if r["n"]}  # delivery ran with now = t: before the run end
    # journal: a Kite buy in the zone and a sell at the last target
    ist = start.astimezone(IST)
    kite = [
        {"trade_id": "T1", "order_id": "O1", "exchange": "NSE", "tradingsymbol": SYM, "product": "MIS",
         "average_price": c.entry_high, "quantity": c.qty, "transaction_type": "BUY",
         "fill_timestamp": f"{ist:%Y-%m-%d %H:%M}:20"},
        {"trade_id": "T2", "order_id": "O2", "exchange": "NSE", "tradingsymbol": SYM, "product": "MIS",
         "average_price": tps[-1], "quantity": c.qty, "transaction_type": "SELL",
         "fill_timestamp": f"{(ist + timedelta(minutes=3)):%Y-%m-%d %H:%M}:10"},
    ]  # fmt: skip
    out = await sync_journal(sm, kite, DAY, start + timedelta(minutes=5), cfg.delivery.match_window_min)
    assert out == {"fills": 2, "new": 2, "matched": 2}
    async with sm() as s:
        j = await s.get(Journal, c.id)
        assert (
            j.taken and j.entry_qty == c.qty and j.exit_reason == "target" and j.source == "kite"
        )  # Kite wins
        assert j.r_multiple == pytest.approx((tps[-1] - c.entry_high) / c.r, abs=1e-3)
    again = await sync_journal(sm, kite, DAY, start + timedelta(minutes=6), cfg.delivery.match_window_min)
    assert again == {"fills": 2, "new": 0, "matched": 0}
    # card_limit taken: the Kite entry fill counts as a taken trade from its fill time on
    async with sm() as s:
        fill_ts = (await s.get(Journal, c.id)).entry_fill_ts
        assert await strategy_repo.taken_count(s, DAY, fill_ts) == 1
        assert await strategy_repo.taken_count(s, DAY, fill_ts - timedelta(seconds=1)) == 0
        # capital pool: the filled position holds its value until the exit fill
        j = await s.get(Journal, c.id)
        held = await strategy_repo.deployed_value(s, DAY, fill_ts)
        assert held == pytest.approx(c.qty * c.entry_high)
        assert await strategy_repo.deployed_value(s, DAY, j.exit_fill_ts) == 0
        assert await strategy_repo.deployed_value(s, DAY, fill_ts - timedelta(seconds=1)) == 0
    # counterfactuals after the forced exit
    n = await price_candidates(sm, cfg, DAY, datetime.combine(DAY, time(15, 30), IST))
    assert n >= 1
    async with sm() as s:
        cand = await s.get(Candidate, c.candidate_id)
        # priced as if issued at 10:30:05: the entry opens at 10:35, after the 120 s delay, so it fills
        # there like the card did
        assert cand.theoretical_outcome == "target" and cand.tracked_at is not None
    # card review (M9): the closed winner gets the light review, once, without the LLM
    assert await draft_reviews(sm, cfg, None) == 1
    assert await draft_reviews(sm, cfg, None) == 0
    async with sm.begin() as s:
        rv = await s.get(CardReview, c.id)
        assert rv.kind == "win" and rv.suggested in WIN_CAUSES and rv.llm_status == "skipped"
        assert rv.facts["symbol"] == SYM and rv.facts["targets_hit"] == f"{len(tps)} of {len(tps)}"
        assert rv.reviewed_at is None
        await learning_repo.confirm(s, c.id, "as_stated", "clean breakout", start)
    async with sm() as s:
        assert (await s.get(CardReview, c.id)).cause == "as_stated"
        assert ("win", "as_stated", 1) in await learning_repo.cause_counts(s, DAY, DAY)
