"""Champion and challenger on the database (HLD §10.3): propose, judge, approve, roll back."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import delete, select

from app.core.config import load_config
from app.db.models import ChallengerRun, ModelVersion, Replay
from app.db.repos import learning as repo
from app.learning import challenger as ch
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

NOW = datetime(2001, 3, 1, 12, 0, tzinfo=UTC)
START, END = date(2001, 2, 1), date(2001, 2, 2)


async def test_propose_judge_approve_and_roll_back(sessions):  # noqa: F811
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    async with sessions() as s:
        if await repo.champion(s) is not None:
            pytest.skip("a real champion exists in this database; not touching it")
    ids: list[int] = []
    try:
        async with sessions.begin() as s:
            mv, run_id = await ch.propose(s, loaded, {"strategy.t_min": 0.3}, "test", "manual", START, END)
            ids.append(mv.id)
            run = await s.get(ChallengerRun, run_id)
            a, b = await s.get(Replay, run.champion_replay_id), await s.get(Replay, run.challenger_replay_id)
            assert a.overrides is None and b.overrides == {"strategy.t_min": 0.3}
            assert b.config_version.startswith("L") and a.config_version == loaded.version
            a.status = b.status = "done"  # same transaction: the replay worker never sees them queued
        with pytest.raises(ch.ProposalError, match="same as the champion"):
            async with sessions.begin() as s:
                await ch.propose(s, loaded, {"strategy.t_min": 0.2}, "no change", "manual", START, END)
        with pytest.raises(ch.ProposalError, match="not learnable"):
            async with sessions.begin() as s:
                await ch.propose(s, loaded, {"strategy.capital": 1.0}, "x", "manual", START, END)
        # two empty replays: judged, but no trades, so not eligible and not approvable
        assert await ch.settle(sessions, loaded.config, NOW) >= 1
        async with sessions() as s:
            run = await repo.latest_run(s, mv.id)
            assert run.status == "done" and run.eligible is False and run.challenger_metrics["trades"] == 0
        with pytest.raises(ch.ProposalError, match="promotion rules"):
            async with sessions.begin() as s:
                await ch.approve(s, loaded, mv.id, "ok", NOW)
        async with sessions.begin() as s:  # pretend it passed
            (await repo.latest_run(s, mv.id)).eligible = True
        async with sessions.begin() as s:
            await ch.approve(s, loaded, mv.id, "approved in test", NOW)
        async with sessions() as s:
            eff = await ch.effective(s, loaded.config, loaded.version)
            assert (
                eff.cfg.strategy.t_min == 0.3 and eff.champion_id == mv.id and eff.version != loaded.version
            )
        # a second challenger builds on the champion; approving it retires the first
        async with sessions.begin() as s:
            mv2, run2 = await ch.propose(s, loaded, {"strategy.s_min": 0.35}, "test 2", "manual", START, END)
            ids.append(mv2.id)
            assert mv2.overrides == {"strategy.s_min": 0.35, "strategy.t_min": 0.3}
            r2 = await s.get(ChallengerRun, run2)
            r2.status, r2.eligible = "done", True
            for rid in (r2.champion_replay_id, r2.challenger_replay_id):
                (await s.get(Replay, rid)).status = "done"
        async with sessions.begin() as s:
            await ch.approve(s, loaded, mv2.id, "second", NOW)
        async with sessions.begin() as s:
            assert (await s.get(ModelVersion, mv.id)).status == "retired"
            await ch.restore(s, loaded, mv.id, "roll back to the first", NOW)
        async with sessions() as s:
            assert (await repo.champion(s)).id == mv.id
            assert (await s.get(ModelVersion, mv2.id)).status == "retired"
        async with sessions.begin() as s:
            await ch.restore(s, loaded, None, "back to the file", NOW)
        async with sessions() as s:
            eff = await ch.effective(s, loaded.config, loaded.version)
            assert eff.overrides == {} and eff.version == loaded.version and await repo.champion(s) is None
    finally:
        async with sessions.begin() as s:
            runs = (await s.scalars(select(ChallengerRun).where(ChallengerRun.challenger_id.in_(ids)))).all()
            replay_ids = [x for r in runs for x in (r.champion_replay_id, r.challenger_replay_id) if x]
            await s.execute(delete(ModelVersion).where(ModelVersion.id.in_(ids)))
            await s.execute(delete(Replay).where(Replay.id.in_(replay_ids)))
