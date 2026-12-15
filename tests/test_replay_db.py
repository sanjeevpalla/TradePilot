"""A replay of the synthetic day end to end against the local Postgres (skipped when it is not reachable).

Same 2001 day as the strategy test: the replay rebuilds the triggers (every 5-minute close and the news),
runs the pipeline point in time with its own replay id, tracks and prices, and stores a summary. Live
tables are untouched and the metrics read the replay apart from live results.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from sqlalchemy import delete, func, select, update

from app.core.config import load_config
from app.db.models import Candidate, EventClusterVersion, NewsItem, PipelineRun, TradeCard
from app.db.repos import metrics as metrics_repo
from app.db.repos import strategy as strategy_repo
from app.ingest.calendar import TradingCalendar
from app.metrics import service as metrics
from app.replay.engine import run_replay
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_reaction import IST
from tests.test_strategy_db import DAY, SYM, _cleanup, seed


async def test_replay_of_a_day_is_point_in_time_and_kept_apart(sessions):  # noqa: F811
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    cfg = loaded.config
    cid = None
    await _cleanup(sessions)
    try:
        cid = await seed(sessions, loaded)
        cal = TradingCalendar()
        cal.load([])
        async with sessions.begin() as s:
            rp = await metrics_repo.add_replay(s, start_day=DAY, end_day=DAY, config_version=loaded.version,
                                               note="test", status="queued")  # fmt: skip
            rid = rp.id
        now = lambda: datetime.combine(DAY, time(18, 0), IST)  # noqa: E731
        assert await run_replay(sessions, cfg, loaded.version, cal, rid, now) == "done"
        async with sessions() as s:
            rp = await metrics_repo.get_replay(s, rid)
            assert rp.status == "done" and rp.days_total == rp.days_done == 1 and rp.runs >= 75
            assert rp.cards >= 1 and rp.summary["cards"] == rp.cards
            # every row is the replay's; nothing live was written
            runs = await s.scalar(
                select(func.count()).select_from(PipelineRun).where(PipelineRun.replay_id == rid)
            )
            assert runs == rp.runs
            assert await strategy_repo.cards_as_of(s, DAY, now()) == []
            card = (await s.scalars(select(TradeCard).where(TradeCard.replay_id == rid))).first()
            assert card.symbol == SYM and card.sent_at is not None and card.why_source == "template"
            # the first card comes from the news run (scoped), before the next candle close
            first = await s.get(PipelineRun, (await s.get(Candidate, card.candidate_id)).run_id)
            assert first.trigger in ("new_cluster", "candle_close") and first.ts <= card.approved_at
            # no 1-minute candles: the card expired untriggered and every candidate is priced as no data
            assert card.status == "expired"
            priced = (await s.scalars(select(Candidate).where(Candidate.replay_id == rid))).all()
            with_plans = [c for c in priced if c.shadow]
            assert with_plans and all(c.tracked_at is not None for c in with_plans)
            assert {tuple(v) for c in with_plans for v in c.shadow["outcomes"].values()} == {
                ("no_data", None, 0)
            }
            # metrics read the replay apart from live
            perf = await metrics.performance(s, cfg, DAY, DAY, rid)
            assert perf["cards"] == rp.cards and perf["entered"] == 0 and perf["actual"] is None
            assert (await metrics.performance(s, cfg, DAY, DAY, None))["cards"] == 0
            base = await metrics.baselines(s, cfg, DAY, DAY, rid)
            tracked = [c for c in priced if c.tracked_at is not None]
            assert base["candidates_priced"] == len(tracked) and "Technical only" in base["scorers"]
            # the synthetic day's candles end at 10:30: runs 10 minutes later use no stale prices
            stale = [c for c in priced if c.status == "no_technicals" and "since 10:30" in c.reason]
            assert stale and all(c.ts.astimezone(IST).time() > time(10, 40) for c in stale)
            assert isinstance(await metrics.vetoes(s, cfg, DAY, DAY, rid), list)
            assert "regime" in await metrics.breakdowns(s, cfg, DAY, DAY, rid)
            assert (
                perf["point_in_time"]["trades"] == perf["entered"] and perf["point_in_time"]["flagged"] == 0
            )

        # Point-in-time flags (HLD §10.2): the card's news version is pre_cutoff and its earliest report's
        # time is assumed; a later exact report does not clear it
        pub = datetime.combine(DAY, time(9, 50), IST)
        async with sessions.begin() as s:
            items = [
                NewsItem(source="test_pit", source_type="media", source_uid=f"pit{i}", headline="h",
                         content_hash="0" * 64, published_at=pub + timedelta(minutes=5 * i), fetched_at=pub,
                         ts_quality=q, raw={})
                for i, q in enumerate(("backfill_assumed", "exchange_exact"))
            ]  # fmt: skip
            s.add_all(items)
            await s.flush()
            cards = (await s.scalars(select(TradeCard).where(TradeCard.replay_id == rid))).all()
            assert (await metrics_repo.pit_flags(s, cards)) == {c.id: [] for c in cards}
            await s.execute(
                update(EventClusterVersion)
                .where(EventClusterVersion.cluster_id == cid)
                .values(pre_cutoff=True, item_ids=[i.id for i in items])
            )
            flags = await metrics_repo.pit_flags(s, cards)
            assert flags == {c.id: ["pre_cutoff", "backfill_assumed"] for c in cards}
            assert "point_in_time" in await metrics.breakdowns(s, cfg, DAY, DAY, rid)
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(NewsItem).where(NewsItem.source == "test_pit"))
        await _cleanup(sessions, cid)
