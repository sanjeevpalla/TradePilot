"""LLM entity linking and the review queue end to end against the local Postgres (HLD §5.1.4, §9.2).

Items are dated 2001 with their own ``test_`` sources; review rows are removed by item id and alias text.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, or_, select, update

from app.core.clock import SimClock
from app.core.config import Settings, load_config
from app.db.models import EntityReview, EventCluster, NewsItem
from app.db.repos import clusters as repo
from app.db.repos import entities as review_repo
from app.db.repos import news as news_repo
from app.db.session import make_engine, make_sessionmaker
from app.gatekeeper.categories import CategoryMap
from app.gatekeeper.engine import Gatekeeper
from app.gatekeeper.setup import build_linker
from app.llm.client import LlmResult
from tests.conftest import ROOT
from tests.test_gatekeeper_db import FakeEmbedder, T, raw

UNIVERSE = {"HYUNDAI", "JINDALSTEL", "KOTAKBANK", "TATASTEEL", "INFY"}


@pytest.fixture
async def sessions():
    engine = make_engine(Settings().database_url)
    try:
        async with engine.connect() as c:
            await c.exec_driver_sql("SELECT 1 FROM entity_review LIMIT 1")
    except Exception:
        await engine.dispose()
        pytest.skip("Postgres with migration 0027 not reachable")
    yield make_sessionmaker(engine)
    await engine.dispose()


class FakeLlm:
    """link_entity by a headline word; suggest_aliases from a fixed list."""

    enabled = True

    def __init__(self, links: dict[str, dict | None], aliases: list[str]):
        self.links, self.aliases, self.calls = links, aliases, []

    async def run(self, task, payload, user_text, schema, model_cls):
        self.calls.append((task, payload))
        if task == "suggest_aliases":
            out = {"aliases": self.aliases}
        else:
            out = next((v for k, v in self.links.items() if k in payload["headline"]), None)
            if out is None:
                return LlmResult("timeout", None, "fake", "v1", error="no answer")
        return LlmResult("ok", model_cls.model_validate(out).model_dump(mode="json"), "fake", "v1")


async def decide(sm, item_id, status, at, **values):
    async with sm.begin() as s:
        await s.execute(update(EntityReview).where(EntityReview.item_id == item_id)
                        .values(status=status, decided_at=at, **values))  # fmt: skip


async def test_llm_links_review_queue_and_aliases(sessions):
    prefix = f"test_er{uuid.uuid4().hex[:8]}"
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    clock = SimClock(T)

    async def universe(_day):
        return UNIVERSE

    alias_new = f"Hyundai {prefix}"
    llm = FakeLlm(
        {
            "Hyundai Cars": {"links": [{"symbol": "HYUNDAI", "name": "Hyundai"}]},
            "Gaurav Jindal": {"links": [{"symbol": "JINDALSTEL", "name": "Jindal"}]},
            "Kotak AMC": {"links": []},
            # "Tata": no answer (timeout) -> queued with its candidates
        },
        [alias_new, "Tata", "Kotak Mahindra Bank", "Infosys"],
    )
    gk = Gatekeeper(loaded.config, sessions, build_linker(loaded),
                    CategoryMap(loaded.side_yaml("filing_categories.yaml")), FakeEmbedder(), clock, universe,
                    source_prefix=prefix, llm=llm)  # fmt: skip
    items = [
        raw(prefix, "mint", "1", "Hyundai Cars To Get Costlier From January", 0, publisher="Mint"),
        raw(prefix, "mint", "2", "Who is Gaurav Jindal? Meet the BCG partner joining Blackstone", 0,
            publisher="Mint"),
        raw(prefix, "mint", "3", "Budget 2027: strategic divestment push, says Kotak AMC's Nilesh Shah", 0,
            publisher="Mint"),
        raw(prefix, "mint", "4", "Tata group firm plans steel unit in Odisha", 0, publisher="Mint"),
        raw(prefix, "mint", "5", "Cricket: India beat Australia in Perth", 0, publisher="Mint"),
        raw(prefix, "mint", "6", "Infosys wins large order", 0, publisher="Mint"),
    ]  # fmt: skip
    try:
        async with sessions.begin() as s:
            await news_repo.insert_new(s, items)
        clock.set(T + timedelta(minutes=1))
        await gk.warm()
        assert await gk.run_batch() == 6
        async with sessions() as s:
            got = {i.source_uid: i for i in (await s.scalars(
                select(NewsItem).where(NewsItem.source.startswith(prefix)))).all()}  # fmt: skip
            ids = [i.id for i in got.values()]
            rows = {r.item_id: r for r in (await s.scalars(
                select(EntityReview).where(EntityReview.item_id.in_(ids)))).all()}  # fmt: skip
        method = {u: i.link["method"] for u, i in got.items()}
        assert method == {
            "1": "llm",
            "2": "llm",
            "3": "llm_none",
            "4": "llm_failed",
            "5": "none",
            "6": "alias",
        }
        assert [c[1]["candidates"] for c in llm.calls if c[1]["headline"].startswith("Hyundai")] == [
            {"HYUNDAI": ["Hyundai Motor India", "Hyundai India"]}
        ]
        assert (
            got["1"].dedup_kind == "new"
            and got["3"].dedup_kind == "dropped"
            and got["4"].dedup_kind == "dropped"
        )
        hy, js = got["1"].cluster_id, got["2"].cluster_id
        async with sessions() as s:
            v1 = await repo.latest_version(s, hy)
            assert (await repo.get_cluster(s, hy)).symbols == ["HYUNDAI"]
        assert v1.evidence["entity_confidence"] == "llm"  # grade C until confirmed
        assert set(rows) == {got[u].id for u in ("1", "2", "4")}  # no row when the LLM says "none of them"
        r1, r4 = rows[got["1"].id], rows[got["4"].id]
        assert (r1.method, r1.symbol, r1.alias, r1.status) == ("llm", "HYUNDAI", "Hyundai", "pending")
        assert r4.method == "llm_failed" and r4.symbol is None and "TATASTEEL" in r4.candidates

        # Decisions: confirm Hyundai (and add its alias), link the Tata item by hand, reject the Jindal link.
        t_dec = T + timedelta(minutes=30)
        await decide(sessions, got["1"].id, "approved", t_dec, add_alias=True, alias=alias_new)
        await decide(sessions, got["4"].id, "approved", t_dec, symbol="TATASTEEL")
        await decide(sessions, got["2"].id, "rejected", t_dec)
        clock.set(T + timedelta(minutes=31))
        assert await gk.apply_reviews() == 3
        assert await gk.apply_reviews() == 0  # applied once
        async with sessions() as s:
            v2 = await repo.latest_version(s, hy)
            before = {
                c.id: v for c, v in await repo.versions_as_of(s, T + timedelta(minutes=20), symbol="HYUNDAI")
            }
            jv = await repo.latest_version(s, js)
            j_item = await s.get(NewsItem, got["2"].id)
            tata = await s.get(NewsItem, got["4"].id)
            tv = await repo.latest_version(s, tata.cluster_id)
        # confirmed from the decision on; the past keeps the unconfirmed version
        assert v2.version == v1.version + 1 and v2.available_at == T + timedelta(minutes=31)
        assert v2.evidence["entity_confidence"] == "alias" and before[hy].version == v1.version
        # rejected: item out, the cluster it alone made is retracted
        assert j_item.dedup_kind == "dropped" and j_item.link["method"] == "llm_rejected"
        assert (
            jv.direction == 0
            and jv.evidence["retracted"]
            and jv.evidence_grade == "C"
            and not jv.evidence.get("directions")
        )
        # linked by hand: clustered now, available from the decision
        assert (
            tata.dedup_kind == "new"
            and tata.link["method"] == "manual"
            and tata.available_at == T + timedelta(minutes=31)
        )
        assert tv.evidence["entity_confidence"] == "alias"

        # The approved alias links later items through the table, with no LLM call.
        n_calls = len(llm.calls)
        async with sessions.begin() as s:
            await news_repo.insert_new(
                s, [raw(prefix, "et", "7", f"{alias_new} opens new plant", 40, publisher="ET")]
            )
        clock.set(T + timedelta(minutes=41))
        assert await gk.run_batch() == 1
        async with sessions() as s:
            later = (await s.scalars(select(NewsItem).where(NewsItem.source == f"{prefix}_et"))).one()
        assert (
            later.link["method"] == "alias"
            and later.link["symbols"] == ["HYUNDAI"]
            and len(llm.calls) == n_calls
        )

        # Alias suggestions for the stocks the LLM linked: group names and other stocks' names are dropped.
        assert await gk.suggest_round() == 0  # alias_new is now known; the rest are not usable
        llm.aliases = [f"HMIL {prefix}", "Tata", "Kotak Mahindra Bank"]
        gk._asked.clear()
        assert await gk.suggest_round() == 1
        async with sessions() as s:
            sug = (await s.scalars(select(EntityReview).where(EntityReview.alias == f"HMIL {prefix}"))).one()
            asked = await review_repo.suggested_since(s, T, T + timedelta(hours=1))
        assert (sug.kind, sug.symbol, sug.status) == ("alias", "HYUNDAI", "pending") and asked == {"HYUNDAI"}
        assert await gk.suggest_round() == 0  # asked this week already
    finally:
        async with sessions.begin() as s:
            ids = select(NewsItem.id).where(NewsItem.source.startswith(prefix))
            cids = select(NewsItem.cluster_id).where(NewsItem.source.startswith(prefix))
            await s.execute(delete(EntityReview).where(or_(EntityReview.item_id.in_(ids),
                                                           EntityReview.alias.contains(prefix))))  # fmt: skip
            await s.execute(delete(EventCluster).where(EventCluster.id.in_(cids)))
            await s.execute(delete(NewsItem).where(NewsItem.source.startswith(prefix)))
