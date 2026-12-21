"""Capital pool at the fill (paper auto-take and replays): waiting cards are sized when issued, so each new
entry is cut to what the pool has left when it fills; with nothing left the card is tracked for the record
only, never a trade."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete

from app.db.models import Candle, PipelineRun, Replay, TradeCard
from app.db.repos import strategy as strategy_repo
from app.delivery.tracking import track_cards
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

T0 = datetime(2001, 4, 2, 4, 0, tzinfo=UTC)  # 09:30 IST
DAY = date(2001, 4, 2)
SYMS = ["TEST_POOL_A", "TEST_POOL_B", "TEST_POOL_C"]


async def _cleanup(sm):
    async with sm.begin() as s:
        await s.execute(delete(TradeCard).where(TradeCard.trading_day == DAY))
        await s.execute(delete(PipelineRun).where(PipelineRun.trading_day == DAY))
        await s.execute(delete(Replay).where(Replay.start_day == DAY))
        await s.execute(delete(Candle).where(Candle.symbol.in_(SYMS)))


async def _three_cards(sessions):  # noqa: F811
    """A replay with cards A, B, C (3000 shares at 100 each); A fills at 09:32, B 09:33, C 09:34."""
    async with sessions.begin() as s:
        rp = Replay(start_day=DAY, end_day=DAY, config_version="test", status="running")
        s.add(rp)
        await s.flush()
        run = await strategy_repo.add_run(
            s, ts=T0, trading_day=DAY, trigger="replay", config_version="test", status="done",
            replay_id=rp.id,
        )  # fmt: skip
        ids = []
        for sym in SYMS:
            cand = await strategy_repo.add_candidate(
                s, run_id=run.id, ts=T0, trading_day=DAY, symbol=sym, direction=1, s=0.5, s_raw=0.5,
                late=False, veto_results=[], status="selected", reason="", selected=True,
                replay_id=rp.id,
            )  # fmt: skip
            c = await strategy_repo.add_card(
                s, candidate_id=cand.id, trading_day=DAY, symbol=sym, direction=1, setup="pullback",
                entry_low=99.0, entry_high=100.0, sl=95.0, targets=[110.0], targets_basis="test",
                targets_hit=0, r=5.0, qty=3000, risk_amount=15000.0, risk_pct=3.0, conviction="Medium",
                s=0.5, t=0.3, score=0.4, late=False, why="test", why_source="template", status="new",
                approved_at=T0, valid_until=T0 + timedelta(minutes=45),
                force_exit_at=T0.replace(hour=9, minute=45), replay_id=rp.id,
            )  # fmt: skip
            ids.append(c.id)
        # A fills at 09:32, B at 09:33, C at 09:34; all hold above the stop and below the target
        for k, sym in enumerate(SYMS):
            for i in range(15):
                lo, hi = (99.5, 100.5) if i > k else (101.0, 102.0)
                s.add(Candle(symbol=sym, interval="1m", ts=T0 + timedelta(minutes=i + 1), o=lo, h=hi,
                             l=lo, c=hi, volume=100, oi=None, source="test"))  # fmt: skip
    return rp.id, ids


async def test_entries_cut_to_the_pool_then_record_only(sessions, cfg):  # noqa: F811
    sc = cfg.strategy.model_copy(
        update={"capital_pool": True, "pool_leverage": 1.0, "capital": 500_000, "card_limit": "taken",
                "max_taken": 5}
    )  # fmt: skip
    cfg = cfg.model_copy(update={"strategy": sc})
    await _cleanup(sessions)
    try:
        rp_id, ids = await _three_cards(sessions)
        await track_cards(sessions, cfg, DAY, T0 + timedelta(minutes=10), replay_id=rp_id)
        async with sessions() as s:
            a, b, c = [await s.get(TradeCard, i) for i in ids]
            # A: Rs 3 lakh of the 5 lakh pool; B: cut to the 2 lakh left; C: nothing left, record only:
            # tracked as it would have run (its entry at 09:34), but holding no capital
            assert a.status == "triggered" and a.qty == 3000 and a.qty_capped_by is None
            assert b.status == "triggered" and b.qty == 2000 and b.risk_amount == 10000.0
            assert b.qty_capped_by == "capital" and b.capital_free == 200_000
            assert a.record_only is None and b.record_only is None and c.record_only == "capital"
            assert c.status == "triggered" and c.triggered_at == T0 + timedelta(minutes=4) and c.qty == 3000
            assert c.cancel_reason is None
            assert await strategy_repo.deployed_value(s, DAY, T0 + timedelta(minutes=5), rp_id) == 500_000
            assert await strategy_repo.taken_count(s, DAY, T0 + timedelta(minutes=10), rp_id) == 2
        # a later pass keeps it record only, tracked on to its natural end
        await track_cards(sessions, cfg, DAY, T0 + timedelta(minutes=20), replay_id=rp_id)
        async with sessions() as s:
            c = await s.get(TradeCard, ids[2])
            assert c.record_only == "capital" and c.status == "triggered"
            assert await strategy_repo.taken_count(s, DAY, T0 + timedelta(minutes=20), rp_id) == 2
    finally:
        await _cleanup(sessions)


async def test_waiting_card_record_only_past_the_trade_limit(sessions, cfg):  # noqa: F811
    """No pool, two trades a day: A and B fill; C, still waiting, is tracked for the record only."""
    sc = cfg.strategy.model_copy(update={"capital_pool": False, "card_limit": "taken", "max_taken": 2})
    cfg = cfg.model_copy(update={"strategy": sc})
    await _cleanup(sessions)
    try:
        rp_id, ids = await _three_cards(sessions)
        await track_cards(sessions, cfg, DAY, T0 + timedelta(minutes=10), replay_id=rp_id)
        async with sessions() as s:
            a, b, c = [await s.get(TradeCard, i) for i in ids]
            assert a.status == b.status == "triggered" and a.record_only is None and b.record_only is None
            assert c.record_only == "trade_limit" and c.status == "triggered" and c.cancel_reason is None
    finally:
        await _cleanup(sessions)
