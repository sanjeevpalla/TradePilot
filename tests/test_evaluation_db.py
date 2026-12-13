"""Evaluation set on the database: blind queue, label, second pass, calibration, alpha decay (2001 data)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from app.core.config import load_config
from app.db.models import AlphaDecayResult, Candle, EventCluster, EventClusterVersion, EvidenceCalibration
from app.evaluation import service
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_reaction import IST

SYM = "TEST_EVAL"
PUB = datetime(2001, 2, 12, 10, 0, tzinfo=IST)
NOW = datetime(2001, 2, 20, 12, 0, tzinfo=UTC)


async def _seed(sm) -> int:
    async with sm.begin() as s:
        c = EventCluster(scope="stock", symbols=[SYM], first_seen=PUB, first_available_at=PUB,
                         last_item_at=PUB, latest_version=1, has_primary=True)  # fmt: skip
        s.add(c)
        await s.flush()
        s.add(EventClusterVersion(
            cluster_id=c.id, version=1, available_at=PUB, headline="TEST_EVAL wins order",
            event_type="order_win", event_type_origin="rule", direction=1, materiality=0.9, novelty=1.0,
            credibility_max=1.0,
            source_tier="exchange", source_count=1, item_count=1, item_ids=[], model_agreement=True,
            evidence={"directions": {SYM: 1}, "finbert": {"direction": 1}, "entity_confidence": "alias"},
            evidence_grade="A", trigger_item_id=0, stage="research",
        ))  # fmt: skip
        # the stock rises 2% over the hour, a quarter of it in the first minute; Nifty flat
        for i in range(-3, 70):
            ts = PUB + timedelta(minutes=i)
            px = 100.0 if i < 0 else min(101.0, 100 + 0.5 * i) if i < 2 else min(102.0, 101 + (i - 1) / 58)
            s.add(Candle(symbol=SYM, interval="1m", ts=ts, o=px, h=px, l=px, c=px, volume=100, oi=None,
                         source="test"))  # fmt: skip
            s.add(Candle(symbol="NIFTY", interval="1m", ts=ts, o=20000, h=20000, l=20000, c=20000, volume=0,
                         oi=None, source="test"))  # fmt: skip
        return c.id


async def test_label_second_pass_calibration_and_alpha_decay(sessions):  # noqa: F811
    cfg = load_config(ROOT / "config" / "tradepilot.yaml").config
    cid = await _seed(sessions)
    try:
        async with sessions() as s:
            q = await service.queue(s, cfg, NOW, 50, seed=1)
            mine = [x for x in q if x["cluster_id"] == cid]
            assert mine and mine[0]["symbol"] == SYM and "direction" not in mine[0]  # blind
        async with sessions.begin() as s:
            lb, reading = await service.add_label(
                s, cfg, cluster_id=cid, version=1, symbol=SYM, direction=-1, event_type="order_win",
                materiality="high", true_symbol=SYM.lower(), notes=None, now=NOW,
            )  # fmt: skip
            assert lb.true_symbol == SYM and lb.needs_second_pass and reading["direction"] == 1
            label_id = lb.id
        with pytest.raises(IntegrityError):
            async with sessions.begin() as s:
                again = {"direction": 1, "event_type": "order_win", "materiality": "high", "true_symbol": SYM}
                ids = {"cluster_id": cid, "version": 1, "symbol": SYM}
                await service.add_label(s, cfg, **ids, notes=None, now=NOW, **again)
        async with sessions() as s:
            assert any(lb.id == label_id for lb, _ in await service.second_pass(s))
            assert all(x["cluster_id"] != cid for x in await service.queue(s, cfg, NOW, 50, seed=1))
        async with sessions.begin() as s:
            fix = {"direction": 1, "event_type": "order_win", "materiality": "high", "true_symbol": SYM}
            lb = await service.confirm_second_pass(s, cfg, label_id, NOW, **fix)
            assert lb.changed_in_second_pass and lb.direction == 1
        async with sessions.begin() as s:
            assert await service.labels_changed(s)
            assert await service.rebuild_calibration(s, NOW) >= 3
        async with sessions() as s:
            rep = await service.report(s, cfg, NOW)
            assert rep["items"] >= 1 and rep["metrics"]["direction"]["target"] == 0.75
        out = await service.run_alpha_decay(sessions, cfg, "2001-02", NOW)
        assert out["events"] == 1 and out["delay_source"] == "assumed" and out["p75_delay_s"] == 300
        async with sessions() as s:
            rep = await service.alpha_report(s, cfg, "2001-02")
            r = next(x for x in rep["rows"] if x["source_tier"] == "*" and x["entry_delay_s"] == 120)
            assert r["mean_total_pct"] == pytest.approx(2.0, abs=0.01)
            # entering at +2 min buys the 10:01 close (100.5): 1.5% of the 2% move is left
            assert r["share_of_move_left"] == pytest.approx(0.746, abs=0.01)
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(EventClusterVersion).where(EventClusterVersion.cluster_id == cid))
            await s.execute(delete(EventCluster).where(EventCluster.id == cid))  # labels cascade
            await s.execute(delete(Candle).where(Candle.symbol.in_([SYM, "NIFTY"]), Candle.source == "test",
                                                 Candle.ts < datetime(2001, 3, 1, tzinfo=UTC)))  # fmt: skip
            await s.execute(delete(EvidenceCalibration).where(EvidenceCalibration.built_at == NOW))
            await s.execute(delete(AlphaDecayResult).where(AlphaDecayResult.month == "2001-02"))
