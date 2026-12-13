"""The gatekeeper pipeline per item (HLD §5.2; Spec v2 §6):

    link -> 1. exact -> 2. near-duplicate -> 3. semantic -> new cluster

1. Exact: same canonical URL, or the same normalized headline (non-filings), as an item clustered in the
   last 24 h. The copy is recorded against that cluster (``exact``) but adds nothing: NSE's RSS copy of a
   filing the JSON already delivered ends here.
2. Near-duplicate: headline character 5-gram Jaccard >= 0.80 with a clustered media item from the last
   24 h. Attached as a duplicate (syndicated) source: it never raises the independent-source count.
3. Semantic: embedding cosine >= 0.88 with an item of a cluster for the same ticker (or a macro cluster),
   active in the last 6 h. Attached as a new source: a new cluster version.
   Primary documents (exchange filings, regulator releases) are events in themselves: two of them are two
   events, so a primary item never joins a cluster that already holds one, and they are matched exactly
   (same URL) but never as near-duplicates of each other.

Each change to a cluster appends a version (HLD §5.1.6). Direction, novelty, facts and the evidence grade
are filled by the Researcher (milestone 5); here the version carries what is known by rule: event type
of filings, default materiality, w_max, source tier and the independent-source count.

Exact and near-duplicate windows are measured from each item's ``fetched_at``, not the wall clock, so a
rebuild over recorded items gives the same clusters as the live run (apart from embedding drift).
"""

from __future__ import annotations

import logging
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST, Clock
from app.core.config import AppConfig
from app.db.models import NewsItem
from app.db.repos import clusters as repo
from app.gatekeeper.categories import CategoryMap
from app.gatekeeper.credibility import Credibility, best_tier
from app.gatekeeper.entities import EntityLinker, LinkResult
from app.gatekeeper.text import embed_text, filing_subject, jaccard, shingles, url_hash
from app.nlp.client import Embedder, EmbedderUnavailable

log = logging.getLogger(__name__)

STREAM = "clusters.updated"
UNMAPPED_KEY = "gatekeeper:unmapped_categories"
PRIMARY_TYPES = ("filing", "policy")
SOURCE_KINDS = ("new", "semantic")  # count as independent sources
ATTACHED_KINDS = ("new", "semantic", "near")

UniverseFn = Callable[[date], Awaitable[set[str]]]


@dataclass
class _Recent:
    fetched_at: datetime
    cluster_id: int
    shingles: frozenset[str]


class NearDupWindow:
    """Clustered media headlines from the last ``window``, compared by exact Jaccard (the item volume —
    a few thousand a day — makes MinHash's approximation unnecessary)."""

    def __init__(self, k: int, window: timedelta):
        self._k = k
        self._window = window
        self._items: deque[_Recent] = deque()

    def __len__(self) -> int:
        return len(self._items)

    def add(self, fetched_at: datetime, cluster_id: int, headline: str) -> None:
        self._items.append(_Recent(fetched_at, cluster_id, shingles(headline, self._k)))

    def best(self, headline: str, at: datetime) -> tuple[int, float] | None:
        while self._items and self._items[0].fetched_at < at - self._window:
            self._items.popleft()
        sh = shingles(headline, self._k)
        best: tuple[int, float] | None = None
        for r in self._items:
            if r.fetched_at > at:
                continue
            j = jaccard(sh, r.shingles)
            if best is None or j > best[1]:
                best = (r.cluster_id, j)
        return best


def _category(item: NewsItem) -> str | None:
    return item.source_category or filing_subject(item.body)


class Gatekeeper:
    def __init__(
        self,
        cfg: AppConfig,
        sessions: async_sessionmaker[AsyncSession],
        linker: EntityLinker,
        categories: CategoryMap,
        embedder: Embedder,
        clock: Clock,
        universe: UniverseFn,
        redis: Redis | None = None,
        stream_maxlen: int = 10_000,
        source_prefix: str | None = None,  # tests: process only their own items
    ):
        g = cfg.gatekeeper
        self._g = g
        self._cfg = cfg
        self._sessions = sessions
        self._linker = linker
        self._categories = categories
        self._cred = Credibility(cfg.credibility)
        self._embedder = embedder
        self._clock = clock
        self._universe_fn = universe
        self._universe: dict[date, set[str]] = {}
        self._redis = redis
        self._maxlen = stream_maxlen
        self._prefix = source_prefix
        self.near = NearDupWindow(g.shingle_chars, timedelta(hours=g.near_dup_window_h))
        self.stats: Counter[str] = Counter()
        self._unmapped: list[str] = []  # filing categories missing from the map, flushed to Redis

    # -- setup --------------------------------------------------------------------------------------------
    async def warm(self) -> None:
        """Seed the near-duplicate window with clustered media items from the window before the queue."""
        async with self._sessions() as s:
            queue = await repo.unprocessed(s, 1, self._prefix)
            ref = queue[0].fetched_at if queue else self._clock.now()
            rows = await repo.recent_clustered(s, ref - timedelta(hours=self._g.near_dup_window_h))
        for r in rows:
            self.near.add(r.fetched_at, r.cluster_id, r.headline)

    async def _universe_for(self, t: datetime) -> set[str]:
        d = t.astimezone(IST).date()
        if d not in self._universe:
            self._universe[d] = await self._universe_fn(d)
            if len(self._universe) > 10:
                self._universe.pop(next(iter(self._universe)))
        return self._universe[d]

    # -- batch --------------------------------------------------------------------------------------------
    async def run_batch(self, *, allow_without_embeddings: bool = False) -> int:
        """Process up to batch_size queued items. Raises EmbedderUnavailable (nothing processed) unless
        ``allow_without_embeddings``, in which case the semantic step is skipped for this batch."""
        async with self._sessions() as s:
            items = await repo.unprocessed(s, self._g.batch_size, self._prefix)
        if not items:
            return 0
        links = [(i, self._linker.link(headline=i.headline, source_type=i.source_type, symbol=i.symbol,
                                       universe=await self._universe_for(i.fetched_at)))
                 for i in items]  # fmt: skip
        todo = [(i, lk) for i, lk in links if lk.linked]
        texts = [embed_text(i.headline, self._company(i, lk), i.source_type == "filing") for i, lk in todo]
        vectors: dict[int, list[float]] = {}
        try:
            vectors = {i.id: v for (i, _), v in zip(todo, await self._embedder.embed(texts), strict=True)}
        except EmbedderUnavailable:
            if not allow_without_embeddings:
                raise
            self.stats["no_embedding"] += len(todo)
        for item, link in links:
            await self._process(item, link, vectors.get(item.id))
        return len(items)

    @staticmethod
    def _company(item: NewsItem, link: LinkResult) -> str | None:
        raw = item.raw or {}
        return raw.get("sm_name") or raw.get("title") or (link.symbols[0] if link.symbols else None)

    def _available_at(self, fetched_at: datetime, now: datetime) -> datetime:
        """processed_at live; a backlog item counts from fetched_at + the assumed processing time (§5.1.6)."""
        if (now - fetched_at).total_seconds() > self._g.backlog_after_s:
            return fetched_at + timedelta(seconds=self._g.assumed_processing_s)
        return now

    # -- one item -----------------------------------------------------------------------------------------
    async def _process(self, item: NewsItem, link: LinkResult, vector: list[float] | None) -> None:
        g = self._g
        now = self._clock.now()
        avail = self._available_at(item.fetched_at, now)
        primary = item.source_type in PRIMARY_TYPES
        uh = url_hash(item.url)
        base = {
            "processed_at": now,
            "available_at": avail,
            "url_hash": uh,
            "link": {
                "symbols": list(link.symbols),
                "method": link.method,
                "macro": link.macro,
                "matched": list(link.matched),
            },  # fmt: skip
        }
        published: tuple[int, int, str, list[str]] | None = None
        async with self._sessions.begin() as s:
            if not link.linked:
                await repo.mark_item(s, item.id, dedup_kind="dropped", **base)
                self.stats["dropped"] += 1
                return

            exact = await repo.find_exact(
                s,
                url_hash=uh,
                content_hash=None if primary else item.content_hash,
                since=item.fetched_at - timedelta(hours=g.exact_window_h),
                until=item.fetched_at,
            )
            if exact is not None:
                await repo.mark_item(s, item.id, dedup_kind="exact", cluster_id=exact[1], **base)
                self.stats["exact"] += 1
                return

            target: int | None = None
            kind = "new"
            if not primary:
                nd = self.near.best(item.headline, item.fetched_at)
                if nd is not None and nd[1] >= g.near_dup_jaccard:
                    target, kind = nd[0], "near"
            if target is None and vector is not None:
                m = await repo.semantic_match(
                    s,
                    vector,
                    symbols=link.symbols,
                    macro=not link.symbols,
                    since=item.fetched_at - timedelta(hours=g.semantic_window_h),
                    until=item.fetched_at,
                    skip_primary_clusters=primary,
                )
                if m is not None and m[1] >= g.semantic_cosine:
                    target, kind = m[0], "semantic"

            if target is None:
                target = await repo.create_cluster(
                    s,
                    scope="stock" if link.symbols else "macro",
                    symbols=list(link.symbols),
                    first_seen=item.published_at,
                    first_available_at=avail,
                    last_item_at=item.fetched_at,
                    has_primary=primary,
                    held=item.source_type == "social",
                )
            await repo.mark_item(s, item.id, dedup_kind=kind, cluster_id=target, embedding=vector, **base)
            cluster = await repo.get_cluster(s, target, for_update=True)
            cluster.last_item_at = max(cluster.last_item_at, item.fetched_at)
            cluster.first_seen = min(cluster.first_seen, item.published_at)
            if primary:
                cluster.has_primary = True
            if cluster.held and item.source_type in ("filing", "news", "policy"):
                cluster.held = False  # confirmed by a news or exchange source (Spec v2 §6)
            self.stats[kind] += 1
            if kind != "near":
                v = await self._new_version(s, cluster, item, avail)
                published = (cluster.id, v, cluster.scope, list(cluster.symbols))
        if not primary:
            self.near.add(item.fetched_at, target, item.headline)
        if published:
            await self._publish(*published, avail)

    async def _new_version(self, s: AsyncSession, cluster, trigger: NewsItem, avail: datetime) -> int:
        items = await repo.cluster_items(s, cluster.id)
        attached = [i for i in items if i.dedup_kind in ATTACHED_KINDS]
        sources = [i for i in attached if i.dedup_kind in SOURCE_KINDS]
        event_type, origin, category = self._event_type(cluster.scope, attached)
        et = self._cfg.event_types.get(event_type)
        prev = await repo.latest_version(s, cluster.id)
        methods = {(i.link or {}).get("method") for i in attached}
        evidence = {
            "entity_confidence": "source"
            if "source" in methods
            else ("alias" if "alias" in methods else "macro"),
            "event_type_origin": origin,
            "category": category,
        }  # fmt: skip
        # The Researcher's last assessment stays in force until it re-assesses this version (HLD §5.3).
        carried: dict = {}
        materiality = et.materiality if et else 0.3
        if prev is not None and prev.stage == "research":
            carried = {f: getattr(prev, f) for f in repo.ASSESSMENT_FIELDS}
            evidence |= {k: prev.evidence[k] for k in repo.ASSESSMENT_EVIDENCE if k in prev.evidence}
            evidence["assessed_version"] = prev.version
            if origin == "none" and prev.event_type_origin == "llm":
                event_type, origin, materiality = prev.event_type, "llm", prev.materiality
                evidence["event_type_origin"] = origin
        cluster.research_pending = True
        v = await repo.add_version(
            s,
            cluster,
            available_at=max(avail, prev.available_at) if prev else avail,
            headline=sources[0].headline if sources else trigger.headline,
            event_type=event_type,
            event_type_origin=origin,
            materiality=materiality,
            credibility_max=max(self._cred.weight(i.source_type, i.publisher) for i in attached),
            source_tier=best_tier([self._cred.tier(i.source_type, i.publisher) for i in attached]),
            source_count=len({i.publisher or i.source for i in sources}),
            item_count=len(attached),
            item_ids=[i.id for i in attached],
            evidence=evidence,
            trigger_item_id=trigger.id,
            **carried,
        )
        return v.version

    def _event_type(self, scope: str, items: Sequence[NewsItem]) -> tuple[str, str, str | None]:
        """Event type by rule from the first filing's exchange category (HLD §5.3.1)."""
        for i in items:
            if i.source_type != "filing":
                continue
            cat = _category(i)
            rule = self._categories.lookup(cat)
            if rule is None:
                if cat:
                    self.stats["unmapped_category"] += 1
                    self._unmapped.append(cat)
                return "other", "none", cat
            return rule.event_type, rule.origin, cat
        if scope == "macro":
            return "sector_macro", "rule", None
        return "other", "none", None

    async def _publish(self, cluster_id: int, version: int, scope: str, symbols: list[str], avail) -> None:
        if self._redis is None:
            return
        try:
            async with self._redis.pipeline(transaction=False) as p:
                p.xadd(STREAM, {"cluster_id": cluster_id, "version": version, "scope": scope,
                                "symbols": ",".join(symbols), "available_at": avail.isoformat()},
                       maxlen=self._maxlen, approximate=True)  # fmt: skip
                for cat in self._unmapped:
                    p.hincrby(UNMAPPED_KEY, cat, 1)
                await p.execute()
            self._unmapped.clear()
        except Exception:
            log.warning("clusters.updated publish failed; the cluster is stored", exc_info=True)


__all__ = ["Gatekeeper", "NearDupWindow", "EmbedderUnavailable"]
