"""What the Fyers backup streams first (``market_repo.backup_feed_focus``): stocks with a live card today,
then stocks with recent news, latest first."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete

from app.db.models import EventCluster, PipelineRun, TradeCard
from app.db.repos import market as market_repo
from app.db.repos import strategy as strategy_repo
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

T0 = datetime(2001, 4, 3, 5, 0, tzinfo=UTC)  # 10:30 IST
DAY = date(2001, 4, 3)
P = "TEST_FOCUS_"


async def _cleanup(sm):
    async with sm.begin() as s:
        await s.execute(delete(TradeCard).where(TradeCard.trading_day == DAY))
        await s.execute(delete(PipelineRun).where(PipelineRun.trading_day == DAY))
        await s.execute(
            delete(EventCluster).where(EventCluster.symbols.overlap([f"{P}{x}" for x in "ABCDEF"]))
        )


async def test_backup_focus_cards_then_latest_news(sessions):  # noqa: F811
    await _cleanup(sessions)
    try:
        async with sessions.begin() as s:
            run = await strategy_repo.add_run(
                s, ts=T0, trading_day=DAY, trigger="test", config_version="test", status="done"
            )
            for sym, status in ((f"{P}A", "triggered"), (f"{P}F", "sl")):  # F: closed, not live
                cand = await strategy_repo.add_candidate(
                    s, run_id=run.id, ts=T0, trading_day=DAY, symbol=sym, direction=1, s=0.5, s_raw=0.5,
                    late=False, veto_results=[], status="selected", reason="", selected=True,
                )  # fmt: skip
                await strategy_repo.add_card(
                    s, candidate_id=cand.id, trading_day=DAY, symbol=sym, direction=1, setup="pullback",
                    entry_low=99.0, entry_high=100.0, sl=95.0, targets=[110.0], targets_basis="test",
                    targets_hit=0, r=5.0, qty=10, risk_amount=50.0, risk_pct=0.1, conviction="Medium",
                    s=0.5, t=0.3, score=0.4, late=False, why="test", why_source="template", status=status,
                    approved_at=T0, valid_until=T0 + timedelta(minutes=45),
                    force_exit_at=T0 + timedelta(hours=4),
                )  # fmt: skip
            for syms, minutes_ago in (
                ([f"{P}B"], 170),
                ([f"{P}C", f"{P}A"], 20),
                ([f"{P}D"], 200),
                ([f"{P}B"], 5),
            ):
                at = T0 - timedelta(minutes=minutes_ago)
                s.add(EventCluster(scope="stock", symbols=syms, first_seen=at, first_available_at=at,
                                   last_item_at=at, latest_version=1, has_primary=False))  # fmt: skip
        async with sessions() as s:
            got = await market_repo.backup_feed_focus(s, DAY, T0 - timedelta(hours=3))
        # A (live card) first; then news newest first: B (5 min), C (20 min); D is older than 3 hours.
        assert [g for g in got if g.startswith(P)] == [f"{P}A", f"{P}B", f"{P}C"]
    finally:
        await _cleanup(sessions)
