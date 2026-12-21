"""Researcher end to end against the local Postgres (skipped when it is not reachable).

Gatekeeper first (real clusters), then the Researcher with a fake FinBERT and a fake LLM. Items are dated
2001 and use ``test_`` sources, so they never meet recorded data and the live worker leaves them alone.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import delete, select

from app.core.clock import SimClock
from app.core.config import load_config
from app.db.models import EventCluster, LlmCall, NewsItem
from app.db.repos import clusters as repo
from app.db.repos import news as news_repo
from app.gatekeeper.categories import CategoryMap
from app.gatekeeper.engine import Gatekeeper
from app.gatekeeper.setup import build_linker
from app.ingest.calendar import TradingCalendar
from app.llm.client import LlmClient, LlmResult
from app.research import service
from app.research.engine import Researcher
from tests.conftest import ROOT
from tests.test_gatekeeper_db import FakeEmbedder, T, raw, sessions  # noqa: F401 (fixture)


class FakeFinBert:
    async def sentiment(self, texts):
        out = []
        for t in texts:
            low = t.casefold()
            if "wins" in low or "order" in low:
                out.append({"positive": 0.9, "negative": 0.05, "neutral": 0.05})
            elif "fire" in low:
                out.append({"positive": 0.05, "negative": 0.9, "neutral": 0.05})
            else:
                out.append({"positive": 0.1, "negative": 0.1, "neutral": 0.8})
        return out


class FakeLlm:
    """Stands in for LlmClient: answers extract_event from a table keyed by a headline word."""

    enabled = True

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    async def run(self, task, payload, user_text, schema, model_cls):
        self.calls.append((task, payload, schema))
        head = payload["reports"][0]["headline"].casefold()
        out = next((v for k, v in self.answers.items() if k in head), None)
        if out is None:
            return LlmResult("timeout", None, "fake", "v1", error="no answer")
        if "event_type" not in schema["properties"]:
            out = {k: v for k, v in out.items() if k != "event_type"}
        return LlmResult("ok", model_cls.model_validate(out).model_dump(mode="json"), "fake", "v1")


async def gatekeep(sm, prefix, items, clock):
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")

    async def universe(_day):
        return {"INFY", "MARUTI", "TCS"}

    gk = Gatekeeper(loaded.config, sm, build_linker(loaded),
                    CategoryMap(loaded.side_yaml("filing_categories.yaml")), FakeEmbedder(), clock, universe,
                    source_prefix=prefix)  # fmt: skip
    async with sm.begin() as s:
        await news_repo.insert_new(s, items)
    await gk.warm()
    await gk.run_batch()
    async with sm() as s:
        mine = NewsItem.source.startswith(prefix)
        ids = select(NewsItem.cluster_id).where(mine, NewsItem.cluster_id.is_not(None))
        rows = (await s.scalars(select(EventCluster).where(EventCluster.id.in_(ids)))).all()
    return loaded, {c.symbols[0] if c.symbols else "macro": c.id for c in rows}


async def cleanup(sm, prefix):
    async with sm.begin() as s:
        ids = select(NewsItem.cluster_id).where(NewsItem.source.startswith(prefix))
        await s.execute(delete(EventCluster).where(EventCluster.id.in_(ids)))
        await s.execute(delete(NewsItem).where(NewsItem.source.startswith(prefix)))


async def test_researcher_assesses_and_scores(sessions):  # noqa: F811
    prefix = f"test_rs{uuid.uuid4().hex[:8]}"
    clock = SimClock(T + timedelta(minutes=10))
    items = [
        raw(prefix, "json", "1", "Infosys Limited has informed the Exchange about Bagging of orders", 0,
            st="filing", publisher="NSE", symbol="INFY", category="Bagging/Receiving of orders/contracts",
            body="Infosys has won an order worth Rs 1,250 crore from a European bank."),
        raw(prefix, "et", "1", "Fire at Maruti Suzuki Manesar plant halts production", 2, publisher="ET"),
        raw(prefix, "mint", "1", "TCS shares in focus ahead of board meet", 3, publisher="Mint"),
    ]  # fmt: skip
    llm = FakeLlm({
        "bagging": {"directions": [{"symbol": "INFY", "direction": "positive"}], "magnitude": "standard",
                    "facts": [{"statement": "Order worth Rs 1,250 crore", "material": True},
                              {"statement": "Order adds 3% to revenue", "material": False}]},
        "fire": {"event_type": "litigation", "directions": [{"symbol": "MARUTI", "direction": "negative"}],
                 "magnitude": "minor", "facts": []},
    })  # fmt: skip
    try:
        loaded, ids = await gatekeep(sessions, prefix, items, clock)
        assert set(ids) == {"INFY", "MARUTI", "TCS"}
        rs = Researcher(loaded.config, sessions, FakeFinBert(), llm, clock)

        # Filing: event type fixed by rule, LLM gives direction and facts; the ungrounded fact is dropped.
        v = await rs.assess(ids["INFY"])
        assert v == 2
        assert "event_type" not in llm.calls[0][2]["properties"]  # narrower schema for rule-typed filings
        async with sessions() as s:
            infy = await repo.latest_version(s, ids["INFY"])
            assert not (await repo.get_cluster(s, ids["INFY"])).research_pending
        assert (infy.stage, infy.event_type, infy.event_type_origin) == ("research", "order_win", "rule")
        assert infy.direction == 1 and infy.model_agreement is True
        assert [f["statement"] for f in infy.facts] == ["Order worth Rs 1,250 crore"]
        assert infy.facts_dropped == 1 and infy.evidence["fact_check"] == "dropped"
        assert infy.evidence_grade == "B"  # a dropped fact keeps it from A
        # Assessed 10 min after fetch: backlog rule, available shortly after the gatekeeper version
        lag = timedelta(seconds=loaded.config.researcher.assumed_processing_s)
        async with sessions() as s:
            gk_v = (await repo.cluster_versions(s, ids["INFY"]))[0]
        assert infy.available_at == gk_v.available_at + lag

        # Media: LLM sets the type; minor halves materiality; FinBERT agrees.
        await rs.assess(ids["MARUTI"])
        async with sessions() as s:
            maruti = await repo.latest_version(s, ids["MARUTI"])
        assert (maruti.event_type, maruti.event_type_origin, maruti.direction) == ("litigation", "llm", -1)
        assert maruti.materiality == pytest.approx(0.35)
        assert maruti.evidence_grade == "B"

        # LLM fails: FinBERT-only direction (neutral here), grade at most B.
        await rs.assess(ids["TCS"])
        async with sessions() as s:
            tcs = await repo.latest_version(s, ids["TCS"])
        assert tcs.direction == 0 and tcs.evidence["llm"]["status"] == "timeout"
        assert tcs.model_agreement is None and tcs.evidence_grade in ("B", "C")

        # S at T + 2 h: INFY positive, MARUTI negative, TCS absent (neutral)
        cal = TradingCalendar()
        t = T + timedelta(hours=2)
        async with sessions() as s:
            out = await service.sentiment_as_of(s, loaded.config, cal, t)
            before = await service.sentiment_as_of(s, loaded.config, cal, gk_v.available_at)
        mine = {k: v for k, v in out.items() if k in ids}
        assert set(mine) == {"INFY", "MARUTI"}
        # INFY: d=1, m=0.7, n=1, w=1.0, k=1 -> 0.7 * 0.65 * 0.5^(120/120)
        assert mine["INFY"].s == pytest.approx(0.7 * 0.65 * 0.5, abs=1e-3)
        assert mine["MARUTI"].s < 0
        # Point in time: before the assessments existed, nothing is scored
        assert not {k for k in before if k in ids}
    finally:
        await cleanup(sessions, prefix)


async def test_new_source_carries_assessment_and_requeues(sessions):  # noqa: F811
    prefix = f"test_rs{uuid.uuid4().hex[:8]}"
    clock = SimClock(T + timedelta(minutes=5))
    llm = FakeLlm({"wins": {"event_type": "order_win", "magnitude": "standard", "facts": [],
                            "directions": [{"symbol": "INFY", "direction": "positive"}]}})  # fmt: skip
    try:
        loaded, ids = await gatekeep(
            sessions,
            prefix,
            [raw(prefix, "et", "1", "Infosys wins large order from bank", 0, publisher="ET")],
            clock,
        )
        rs = Researcher(loaded.config, sessions, FakeFinBert(), llm, clock)
        assert await rs.assess(ids["INFY"]) == 2

        # A second outlet joins (semantic): the gatekeeper version keeps direction and queues a reassessment.
        clock.set(T + timedelta(minutes=20))
        await gatekeep(sessions, prefix, [raw(prefix, "mint", "1", "Infosys bags order worth $1 bn", 15,
                                              publisher="Mint")], clock)  # fmt: skip
        async with sessions() as s:
            c = await repo.get_cluster(s, ids["INFY"])
            v3 = await repo.latest_version(s, ids["INFY"])
        assert c.research_pending and v3.stage == "gatekeeper" and v3.source_count == 2
        assert v3.direction == 1 and v3.event_type == "order_win" and v3.evidence["assessed_version"] == 2

        # Backlog rule: assessed much later -> available shortly after the gatekeeper version
        clock.set(T + timedelta(hours=3))
        assert await rs.assess(ids["INFY"]) == 4
        async with sessions() as s:
            v4 = await repo.latest_version(s, ids["INFY"])
        assert v4.available_at == v3.available_at + timedelta(
            seconds=loaded.config.researcher.assumed_processing_s
        )
    finally:
        await cleanup(sessions, prefix)


async def test_llm_client_reuses_stored_output(sessions):  # noqa: F811
    """A stored ok call is answered from llm_call even with no API key (replay)."""
    from pydantic import BaseModel

    from app.core.config import LlmConfig, LlmTaskConfig
    from app.llm import store

    class Out(BaseModel):
        x: int

    task = f"test_{uuid.uuid4().hex[:8]}"
    cfg = LlmConfig(
        enabled=True, replay_only=True, tasks={task: LlmTaskConfig(model="m", prompt_version="v1")}
    )
    llm = LlmClient(cfg, sessions, api_key="")
    payload, schema = {"a": 1}, {"type": "object"}
    try:
        assert not llm.live and llm.enabled
        miss = await llm.run(task, payload, "", schema, Out)
        assert miss.status == "off"
        async with sessions.begin() as s:
            await store.record(s, task=task, model="m", prompt_version="v1",
                               input_hash=store.input_hash({"payload": payload, "schema": schema}),
                               input=payload, output={"x": 7}, status="ok")  # fmt: skip
        hit = await llm.run(task, payload, "", schema, Out)
        assert hit.ok and hit.reused and hit.output == {"x": 7}
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(LlmCall).where(LlmCall.task == task))


async def test_rejected_key_turns_the_llm_off(sessions):  # noqa: F811
    """A 401 from Anthropic is recorded once; later calls are not sent and the mode says why."""
    import anthropic
    import httpx
    from pydantic import BaseModel

    from app.core.config import LlmConfig, LlmTaskConfig
    from app.research.setup import llm_mode

    class Out(BaseModel):
        x: int

    class Rejecting:
        calls = 0

        async def create(self, **_):
            Rejecting.calls += 1
            req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            resp = httpx.Response(401, request=req)
            raise anthropic.AuthenticationError("bad key", response=resp, body=None)

    task, model = "extract_event", f"test_{uuid.uuid4().hex[:8]}"  # a real prompt file, a test model
    cfg = LlmConfig(
        enabled=True,
        tasks={task: LlmTaskConfig(model=model, prompt_version="v1")},
        training_cutoff={model: date(2026, 6, 30)},
    )
    llm = LlmClient(cfg, sessions, api_key="not-a-real-key")
    await llm.aclose()  # the real client is never used
    llm._client = type("C", (), {"messages": Rejecting()})()
    try:
        assert llm_mode(llm) == "live"
        first = await llm.run(task, {"a": 1}, "", {"type": "object"}, Out)
        assert first.status == "error" and "authentication" in first.error
        assert llm_mode(llm) == "key_rejected" and not llm.enabled
        second = await llm.run(task, {"a": 2}, "", {"type": "object"}, Out)
        assert second.status == "off" and Rejecting.calls == 1
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(LlmCall).where(LlmCall.model == model))


async def test_cluster_waits_when_no_model_can_read_it(sessions):  # noqa: F811
    from app.nlp.client import EmbedderUnavailable

    class Down:
        async def sentiment(self, texts):
            raise EmbedderUnavailable("down")

    prefix = f"test_rs{uuid.uuid4().hex[:8]}"
    clock = SimClock(T + timedelta(minutes=5))
    try:
        items = [raw(prefix, "et", "1", "Infosys wins large order from bank", 0, publisher="ET")]
        loaded, ids = await gatekeep(sessions, prefix, items, clock)
        rs = Researcher(loaded.config, sessions, Down(), None, clock)
        with pytest.raises(EmbedderUnavailable):
            await rs.assess(ids["INFY"])
        async with sessions() as s:
            assert (await repo.get_cluster(s, ids["INFY"])).research_pending
            assert (await repo.latest_version(s, ids["INFY"])).stage == "gatekeeper"
    finally:
        await cleanup(sessions, prefix)


async def test_ok_records_survive_the_generic_plan(sessions):  # noqa: F811
    """Postgres plans a prepared statement generically from its 6th run on one connection; the ON CONFLICT
    target must still match the partial unique index then, so the predicate is SQL, not a parameter."""
    from app.llm import store

    task = f"test_{uuid.uuid4().hex[:8]}"
    try:
        async with sessions.begin() as s:  # one connection: the same prepared INSERT runs 8 times
            for i in range(8):
                await store.record(s, task=task, model="m", prompt_version="v1", input_hash=f"h{i}",
                                   input={"i": i}, output={"x": i}, status="ok")  # fmt: skip
            await store.record(s, task=task, model="m", prompt_version="v1", input_hash="h0",
                               input={"i": 0}, output={"x": 99}, status="ok")  # fmt: skip
        async with sessions() as s:
            rows = (await s.scalars(select(LlmCall).where(LlmCall.task == task))).all()
        assert len(rows) == 8  # the duplicate of h0 is dropped, not an error
        assert next(r for r in rows if r.input_hash == "h0").output == {"x": 0}
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(LlmCall).where(LlmCall.task == task))
