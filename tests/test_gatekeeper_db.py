"""Gatekeeper end to end against the local Postgres (skipped when it is not reachable).

Items are dated 2001 and use their own ``test_`` sources, so they never meet recorded data, and the live
worker leaves them alone.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app.core.clock import SimClock
from app.core.config import Settings, load_config
from app.db.models import EventCluster, NewsItem
from app.db.repos import clusters as repo
from app.db.repos import news as news_repo
from app.db.session import make_engine, make_sessionmaker
from app.gatekeeper.categories import CategoryMap
from app.gatekeeper.engine import Gatekeeper
from app.gatekeeper.setup import build_linker
from app.ingest.types import RawItem
from tests.conftest import ROOT

T = datetime(2001, 3, 5, 4, 0, tzinfo=UTC)  # 09:30 IST
DIM = 384
# A PIB release in Hindi
HINDI = "\u0930\u0947\u092a\u094b \u0926\u0930 \u092e\u0947\u0902 \u092c\u0926\u0932\u093e\u0935"


@pytest.fixture
async def sessions():
    engine = make_engine(Settings().database_url)
    try:
        async with engine.connect() as c:
            await c.exec_driver_sql("SELECT 1 FROM event_cluster LIMIT 1")
    except Exception:
        await engine.dispose()
        pytest.skip("Postgres with migration 0005 not reachable")
    yield make_sessionmaker(engine)
    await engine.dispose()


class FakeEmbedder:
    """Texts containing the same topic word get the same unit vector; others get distinct ones."""

    TOPICS = ("order", "repo rate")

    def __init__(self):
        self.calls = 0

    async def embed(self, texts):
        self.calls += 1
        out = []
        for t in texts:
            low = t.casefold()
            topic = next((k for k in self.TOPICS if k in low), None)
            idx = (
                self.TOPICS.index(topic)
                if topic
                else 10 + int(hashlib.sha1(low.encode()).hexdigest(), 16) % 300
            )
            v = [0.0] * DIM
            v[idx] = 1.0
            out.append(v)
        return out


def raw(prefix, suffix, uid, headline, minutes, *, st="news", publisher=None, symbol=None, url=None,
        category=None, body=None) -> RawItem:  # fmt: skip
    t = T + timedelta(minutes=minutes)
    return RawItem(source=f"{prefix}_{suffix}", source_type=st, source_uid=uid, headline=headline,
                   published_at=t, fetched_at=t, ts_quality="feed", publisher=publisher, body=body, url=url,
                   source_category=category, symbol=symbol, raw={})  # fmt: skip


async def test_gatekeeper_end_to_end(sessions):
    prefix = f"test_gk{uuid.uuid4().hex[:8]}"
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    cfg = loaded.config
    clock = SimClock(T)
    emb = FakeEmbedder()

    async def universe(_day):
        return {"INFY", "RELIANCE"}

    cats = CategoryMap(loaded.side_yaml("filing_categories.yaml"))
    gk = Gatekeeper(cfg, sessions, build_linker(loaded), cats, emb, clock, universe, source_prefix=prefix)

    url = f"https://nsearchives.nseindia.in/corporate/{prefix}_INFY_order.pdf"
    first = [
        raw(prefix, "json", "1", "Infosys Limited has informed the Exchange about Bagging of orders",
            0, st="filing", publisher="NSE", symbol="INFY", url=url,
            category="Bagging/Receiving of orders/contracts"),
        raw(prefix, "rss", "1", "Infosys Limited: Infosys Limited has informed the Exchange about Bagging",
            1, st="filing", publisher="NSE", url=url.replace("https://", "http://"),
            body="... |SUBJECT: Bagging/Receiving of orders/contracts (Sub-para 4-Para B)"),
    ]  # fmt: skip
    news = "Infosys wins $2 billion order from European bank"
    second = [
        raw(prefix, "et", "a", news, 3, publisher="ET Markets"),
        raw(prefix, "mint", "a", news + " - report", 4, publisher="Mint"),
        raw(prefix, "json", "2", "Infosys Limited has informed the Exchange about new order pipeline update",
            5, st="filing", publisher="NSE", symbol="INFY", category="General Updates"),
        raw(prefix, "et", "b", "Cricket: India beat Australia in Perth", 6, publisher="ET Markets"),
        raw(prefix, "rbi", "a", "RBI keeps repo rate unchanged at 6.5%", 7, st="policy", publisher="RBI"),
        raw(prefix, "rbi", "b", "Governor's statement on repo rate", 7, st="policy", publisher="RBI"),
        raw(prefix, "pib", "a", HINDI, 7, st="policy", publisher="PIB"),
        raw(prefix, "mint", "old", "Reliance Industries to buy stake in solar firm", -60, publisher="Mint"),
    ]  # fmt: skip
    try:
        async with sessions.begin() as s:
            await news_repo.insert_new(s, first)
        clock.set(T + timedelta(minutes=1, seconds=5))
        await gk.warm()
        assert await gk.run_batch() == 2

        async with sessions.begin() as s:
            await news_repo.insert_new(s, second)
        clock.set(T + timedelta(minutes=8))
        assert await gk.run_batch() == 8
        assert await gk.run_batch() == 0

        async with sessions() as s:
            items = {(i.source.removeprefix(prefix + "_"), i.source_uid): i for i in (await s.scalars(
                select(NewsItem).where(NewsItem.source.startswith(prefix)))).all()}  # fmt: skip
        k = {key: i.dedup_kind for key, i in items.items()}
        assert k == {("json", "1"): "new", ("rss", "1"): "exact", ("et", "a"): "semantic",
                     ("mint", "a"): "near", ("json", "2"): "new", ("et", "b"): "dropped",
                     ("rbi", "a"): "new", ("rbi", "b"): "new", ("pib", "a"): "dropped",
                     ("mint", "old"): "new"}  # fmt: skip

        c1 = items[("json", "1")].cluster_id
        assert (
            items[("rss", "1")].cluster_id
            == c1
            == items[("et", "a")].cluster_id
            == items[("mint", "a")].cluster_id
        )
        assert items[("json", "2")].cluster_id != c1  # two filings are two events
        assert items[("rbi", "b")].cluster_id != items[("rbi", "a")].cluster_id  # so are two RBI releases
        assert items[("pib", "a")].link["method"] == "not_english"
        assert items[("et", "b")].cluster_id is None and items[("et", "b")].available_at is not None
        assert items[("rss", "1")].link["method"] == "alias"  # RSS filings carry no symbol

        # Items processed within 2 min of fetch are available when processed; later ones (backlog) count
        # from fetch + 10 s, so a rebuild or a worker outage does not shift them in time.
        assert items[("rbi", "a")].available_at == T + timedelta(minutes=8)
        assert items[("et", "a")].available_at == T + timedelta(minutes=3, seconds=10)
        assert items[("mint", "old")].available_at == T + timedelta(minutes=-60, seconds=10)

        async with sessions() as s:
            v = await repo.cluster_versions(s, c1)
            cl = await repo.get_cluster(s, c1)
            macro = await s.get(EventCluster, items[("rbi", "a")].cluster_id)
            mv = await repo.latest_version(s, macro.id)
            # Point in time: just before the media source joined, the cluster had one source.
            before = await repo.versions_as_of(s, T + timedelta(minutes=3), symbol="INFY")
            after = await repo.versions_as_of(s, T + timedelta(minutes=9), symbol="INFY")
        assert [x.version for x in v] == [1, 2]  # exact and near copies add no version
        assert (v[0].event_type, v[0].event_type_origin, v[0].materiality) == ("order_win", "rule", 0.7)
        assert (v[0].source_count, v[0].source_tier, v[0].credibility_max) == (1, "exchange", 1.0)
        assert (v[1].source_count, v[1].item_count) == (2, 2)  # NSE + ET Markets
        assert v[1].evidence["entity_confidence"] == "source"
        assert cl.scope == "stock" and cl.symbols == ["INFY"] and cl.has_primary
        assert macro.scope == "macro" and mv.event_type == "sector_macro" and mv.source_tier == "exchange"
        assert {c.id: ver.version for c, ver in before}[c1] == 1
        assert {c.id: ver.version for c, ver in after}[c1] == 2
    finally:
        async with sessions.begin() as s:
            ids = select(NewsItem.cluster_id).where(NewsItem.source.startswith(prefix))
            await s.execute(delete(EventCluster).where(EventCluster.id.in_(ids)))
            await s.execute(delete(NewsItem).where(NewsItem.source.startswith(prefix)))


async def test_gatekeeper_waits_for_embeddings_unless_degraded(sessions):
    from app.nlp.client import EmbedderUnavailable

    class Down:
        async def embed(self, texts):
            raise EmbedderUnavailable("down")

    prefix = f"test_gk{uuid.uuid4().hex[:8]}"
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")

    async def universe(_day):
        return {"INFY"}

    gk = Gatekeeper(loaded.config, sessions, build_linker(loaded), CategoryMap({}), Down(), SimClock(T),
                    universe, source_prefix=prefix)  # fmt: skip
    try:
        async with sessions.begin() as s:
            await news_repo.insert_new(s, [raw(prefix, "et", "x", "Infosys shares rise", 0, publisher="ET")])
        with pytest.raises(EmbedderUnavailable):
            await gk.run_batch()
        assert await gk.run_batch(allow_without_embeddings=True) == 1
        assert gk.stats["no_embedding"] == 1 and gk.stats["new"] == 1
    finally:
        async with sessions.begin() as s:
            ids = select(NewsItem.cluster_id).where(NewsItem.source.startswith(prefix))
            await s.execute(delete(EventCluster).where(EventCluster.id.in_(ids)))
            await s.execute(delete(NewsItem).where(NewsItem.source.startswith(prefix)))
