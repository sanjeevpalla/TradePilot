"""Fact Merge (HLD §5.2, §9.2): one canonical event once a second source joins a cluster.

The task's own filtering is tested with a fake client; the Researcher flow runs against the local Postgres
(2001 items with ``test_`` sources, as in test_research_db)."""

from __future__ import annotations

import uuid
from datetime import timedelta

from app.core.clock import SimClock
from app.db.repos import clusters as repo
from app.llm.client import LlmResult
from app.llm.tasks import Report, merge_facts
from app.research.engine import Researcher, covered_by
from tests.test_gatekeeper_db import T, raw, sessions  # noqa: F401 (fixture)
from tests.test_research_db import FakeFinBert, cleanup, gatekeep


def test_covered_by_a_merged_fact():
    merged = "Order worth Rs 1,250 crore per ET; Rs 1,300 crore per Mint"
    assert covered_by("Order worth Rs 1,250 crore", merged)
    assert covered_by("An order of Rs 1250 crore", merged)
    assert not covered_by("Order worth Rs 1,400 crore", merged)  # a figure the merge does not have
    assert covered_by("Deal signed with a European bank", "Infosys signed the deal with a European bank")
    assert not covered_by("Plant shut after fire", "Infosys signed the deal with a European bank")


class Fake:
    enabled = True

    def __init__(self, extract: dict, merge=None):
        self.extract, self.merge, self.calls = extract, merge, []

    async def run(self, task, payload, user_text, schema, model_cls):
        self.calls.append((task, payload))
        if task == "extract_event":
            out = {
                k: v
                for k, v in self.extract.items()
                if k != "event_type" or "event_type" in schema["properties"]
            }
        else:
            out = self.merge(payload) if self.merge else None
        if out is None:
            return LlmResult("timeout", None, "fake", "v1", error="no answer")
        return LlmResult("ok", model_cls.model_validate(out).model_dump(mode="json"), "fake-merge", "v1")


async def test_task_keeps_only_known_reports():
    reports = [Report(1, "ET", T, "a", "x"), Report(2, "Mint", T, "b", "y")]
    fake = Fake({}, lambda p: {"headline": "  Infosys   wins order ", "facts": [
        {"statement": "Order worth Rs 1,250 crore", "material": True, "reports": [1, 2, 7],
         "conflict": False},
        {"statement": "Invented", "material": False, "reports": [9], "conflict": False},
        {"statement": " ", "material": False, "reports": [1], "conflict": False},
    ]})  # fmt: skip
    res, m = await merge_facts(
        fake, symbols={"INFY": "Infosys"}, reports=reports, facts=["Order worth Rs 1,250 crore"]
    )
    assert res.ok and m.headline == "Infosys wins order"
    assert [(f.statement, f.reports) for f in m.facts] == [("Order worth Rs 1,250 crore", [1, 2])]
    task, payload = fake.calls[0]
    assert task == "merge_facts" and payload["facts"] == ["Order worth Rs 1,250 crore"]
    assert [r["publisher"] for r in payload["reports"]] == ["ET", "Mint"]


def _merge(payload):
    n = {r["publisher"]: i for i, r in enumerate(payload["reports"], 1)}
    return {
        "headline": "Infosys wins Rs 1,250 crore order from a European bank",
        "facts": [
            {"statement": "Order worth Rs 1,250 crore per ET; Rs 1,300 crore per Mint", "material": True,
             "reports": [n["ET"], n["Mint"]], "conflict": True},
            {"statement": "Deal runs over 5 years", "material": False, "reports": [n["Mint"]],
             "conflict": False},
            # stated by no report it cites: dropped by the grounding check
            {"statement": "Order adds 4% to revenue", "material": False, "reports": [n["ET"]],
             "conflict": False},
        ],
    }  # fmt: skip


async def test_researcher_merges_once_a_second_source_joins(sessions):  # noqa: F811
    prefix = f"test_mf{uuid.uuid4().hex[:8]}"
    clock = SimClock(T + timedelta(minutes=5))
    extract = {"event_type": "order_win", "magnitude": "standard",
               "directions": [{"symbol": "INFY", "direction": "positive"}],
               "facts": [{"statement": "Order worth Rs 1,250 crore", "material": True}]}  # fmt: skip
    llm = Fake(extract, _merge)
    et = raw(prefix, "et", "1", "Infosys wins large order from bank", 0, publisher="ET",
             body="Infosys won an order worth Rs 1,250 crore from a European bank.")  # fmt: skip
    mint = raw(prefix, "mint", "1", "Infosys bags order worth $1 bn", 15, publisher="Mint",
               body="The deal, valued at Rs 1,300 crore, runs over 5 years.")  # fmt: skip
    try:
        loaded, ids = await gatekeep(sessions, prefix, [et], clock)
        rs = Researcher(loaded.config, sessions, FakeFinBert(), llm, clock)
        await rs.assess(ids["INFY"])
        async with sessions() as s:
            v = await repo.latest_version(s, ids["INFY"])
        assert "merge" not in v.evidence and [t for t, _ in llm.calls] == ["extract_event"]  # one source

        clock.set(T + timedelta(minutes=20))
        await gatekeep(sessions, prefix, [mint], clock)
        llm.extract = dict(
            extract, facts=extract["facts"] + [{"statement": "Deal runs over 5 years", "material": False}]
        )
        await rs.assess(ids["INFY"])
        async with sessions() as s:
            v = await repo.latest_version(s, ids["INFY"])
        assert [t for t, _ in llm.calls][-2:] == ["extract_event", "merge_facts"]
        assert v.headline == "Infosys wins Rs 1,250 crore order from a European bank"
        assert v.facts == [
            {"statement": "Order worth Rs 1,250 crore per ET; Rs 1,300 crore per Mint", "material": True,
             "conflict": True, "sources": ["ET", "Mint"]},
            {"statement": "Deal runs over 5 years", "material": False, "conflict": False,
             "sources": ["Mint"]},
        ]  # fmt: skip
        m = v.evidence["merge"]
        assert (m["status"], m["facts"], m["dropped"], m["conflicts"], m["new_facts"]) == ("ok", 2, 1, 1, 2)
        assert v.facts_dropped == 1 and v.evidence["fact_check"] == "dropped"

        # The next gatekeeper version keeps the canonical headline; with no new facts the merge is kept.
        clock.set(T + timedelta(minutes=30))
        bs = raw(prefix, "bs", "1", "Infosys secures order from European lender", 25, publisher="BS",
                 body="Order worth Rs 1,250 crore.")  # fmt: skip
        await gatekeep(sessions, prefix, [bs], clock)
        async with sessions() as s:
            gk_v = await repo.latest_version(s, ids["INFY"])
        assert gk_v.stage == "gatekeeper" and gk_v.headline == v.headline
        n_merges = sum(1 for t, _ in llm.calls if t == "merge_facts")
        await rs.assess(ids["INFY"])
        async with sessions() as s:
            v2 = await repo.latest_version(s, ids["INFY"])
        assert sum(1 for t, _ in llm.calls if t == "merge_facts") == n_merges
        assert v2.facts == v.facts and v2.headline == v.headline and v2.evidence["merge"]["kept"] is True
    finally:
        await cleanup(sessions, prefix)


async def test_merge_failure_keeps_extracted_facts(sessions):  # noqa: F811
    prefix = f"test_mf{uuid.uuid4().hex[:8]}"
    clock = SimClock(T + timedelta(minutes=20))
    extract = {"event_type": "order_win", "magnitude": "standard",
               "directions": [{"symbol": "INFY", "direction": "positive"}],
               "facts": [{"statement": "Order worth Rs 1,250 crore", "material": True}]}  # fmt: skip
    llm = Fake(extract, None)  # merge_facts times out
    items = [
        raw(prefix, "et", "1", "Infosys wins large order from bank", 0, publisher="ET",
            body="Infosys won an order worth Rs 1,250 crore."),
        raw(prefix, "mint", "1", "Infosys bags order worth $1 bn", 5, publisher="Mint",
            body="Rs 1,250 crore."),
    ]  # fmt: skip
    try:
        loaded, ids = await gatekeep(sessions, prefix, items, clock)
        rs = Researcher(loaded.config, sessions, FakeFinBert(), llm, clock)
        await rs.assess(ids["INFY"])
        async with sessions() as s:
            v = await repo.latest_version(s, ids["INFY"])
        assert v.source_count == 2 and v.evidence["merge"]["status"] == "timeout"
        assert v.facts == [{"statement": "Order worth Rs 1,250 crore", "material": True}]
        assert v.headline == "Infosys wins large order from bank"
    finally:
        await cleanup(sessions, prefix)
