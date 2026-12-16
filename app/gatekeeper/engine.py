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

Entity linking: the alias table first; an item it misses that names a candidate company goes to the LLM
fallback (``app.gatekeeper.llm_link``). Decisions taken in the review queue are applied here
(``apply_reviews``) as new cluster versions available from the decision on, so the past is never rewritten.

Exact and near-duplicate windows are measured from each item's ``fetched_at``, not the wall clock, so a
rebuild over recorded items gives the same clusters as the live run (apart from embedding drift).
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST, Clock
from app.core.config import AppConfig
from app.db.models import EventClusterVersion, NewsItem
from app.db.repos import clusters as repo
from app.db.repos import entities as review_repo
from app.db.repos import market as market_repo
from app.gatekeeper import aliases as alias_build
from app.gatekeeper.categories import CategoryMap
from app.gatekeeper.credibility import Credibility, best_tier
from app.gatekeeper.entities import GENERIC_WORDS, AliasIndex, EntityLinker, LinkResult
from app.gatekeeper.llm_link import LlmLinker
from app.gatekeeper.text import embed_text, filing_subject, jaccard, shingles, url_hash
from app.llm import tasks
from app.llm.client import LlmClient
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


def entity_confidence(items: Sequence[NewsItem]) -> str:
    """The best link among the cluster's items: the source named the stock, the alias table matched (or the
    trader confirmed or made the link), an unconfirmed LLM link, else macro (HLD §5.3.1 evidence grade)."""
    kinds = set()
    for i in items:
        lk = i.link or {}
        m = lk.get("method")
        if m == "llm" and lk.get("confirmed"):
            m = "alias"
        kinds.add({"source": "source", "alias": "alias", "manual": "alias", "llm": "llm"}.get(m, "macro"))
    return next(k for k in ("source", "alias", "llm", "macro") if k in kinds or k == "macro")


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
        llm: LlmClient | None = None,  # link_entity / suggest_aliases; None: no LLM fallback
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
        self._llm = llm
        self._llm_linker = LlmLinker(g, llm, linker.aliases) if llm is not None else None
        self._asked: dict[str, datetime] = {}  # suggest_aliases: symbol -> last asked

    # -- setup --------------------------------------------------------------------------------------------
    async def warm(self) -> None:
        """Load the aliases approved in the review queue, and seed the near-duplicate window with clustered
        media items from the window before the queue."""
        await self.reload_aliases()
        await self.forget_mapped_categories()
        async with self._sessions() as s:
            queue = await repo.unprocessed(s, 1, self._prefix)
            ref = queue[0].fetched_at if queue else self._clock.now()
            rows = await repo.recent_clustered(s, ref - timedelta(hours=self._g.near_dup_window_h))
        for r in rows:
            self.near.add(r.fetched_at, r.cluster_id, r.headline)

    async def forget_mapped_categories(self) -> None:
        """Drop the unmapped-category counts that the map now covers (after filing_categories.yaml grew)."""
        if self._redis is None:
            return
        try:
            seen = await self._redis.hkeys(UNMAPPED_KEY)
            mapped = [c for c in seen if self._categories.lookup(c) is not None]
            if mapped:
                await self._redis.hdel(UNMAPPED_KEY, *mapped)
                log.info("unmapped categories now mapped", extra={"categories": len(mapped)})
        except Exception:
            log.warning("unmapped categories not refreshed", exc_info=True)

    async def reload_aliases(self) -> None:
        async with self._sessions() as s:
            extra = await review_repo.approved_aliases(s)
        index = AliasIndex(self._linker.aliases.base, extra)
        self._linker.set_aliases(index)
        if self._llm_linker is not None:
            self._llm_linker.set_aliases(index)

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
                                       universe=await self._universe_for(i.fetched_at), at=i.fetched_at))
                 for i in items]  # fmt: skip
        links = await self._llm_fallback(links)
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

    async def _llm_fallback(
        self, links: list[tuple[NewsItem, LinkResult]]
    ) -> list[tuple[NewsItem, LinkResult]]:
        """link_entity for the items the alias table missed that name a candidate company (HLD §5.1.4)."""
        ll = self._llm_linker
        if ll is None:
            return links
        jobs: dict[int, tuple[NewsItem, list[str]]] = {}
        for i, lk in links:
            if ll.wants(i, lk) and (cand := ll.candidates(i, await self._universe_for(i.fetched_at))):
                jobs[i.id] = (i, cand)
        if not jobs:
            return links
        async with self._sessions() as s:
            decided = {i: await review_repo.link_decision(s, i) for i in jobs}
        now = self._clock.now()

        async def one(item: NewsItem, cand: list[str]) -> LinkResult:
            d = decided.get(item.id)
            if d is not None and d.status == "rejected":
                return LinkResult((), "llm_rejected", candidates=tuple(cand))
            if d is not None and d.status == "approved" and d.symbol:
                method = "llm" if d.method == "llm" else "manual"
                return LinkResult((d.symbol,), method, matched=(d.alias,) if d.alias else (),
                                  candidates=tuple(cand), confirmed=True)  # fmt: skip
            return await ll.link(item, cand, now)

        done = dict(zip(jobs, await asyncio.gather(*(one(*j) for j in jobs.values())), strict=True))
        for r in done.values():
            self.stats[f"link_{r.method}"] += 1
        return [(i, done.get(i.id, lk)) for i, lk in links]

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
    async def _process(
        self, item: NewsItem, link: LinkResult, vector: list[float] | None, avail: datetime | None = None
    ) -> None:
        """``avail``: when the item becomes usable; by default the processing time (or the backlog rule)."""
        g = self._g
        now = self._clock.now()
        avail = avail or self._available_at(item.fetched_at, now)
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
        if link.candidates:
            base["link"]["candidates"] = list(link.candidates)
        if link.confirmed is not None:
            base["link"]["confirmed"] = link.confirmed
        published: tuple[int, int, str, list[str]] | None = None
        async with self._sessions.begin() as s:
            if link.method in ("llm", "llm_failed"):
                await review_repo.queue_link(
                    s, item_id=item.id, method=link.method, symbol=link.symbols[0] if link.symbols else None,
                    candidates=link.candidates, alias=link.matched[0] if link.matched else None, now=now,
                )  # fmt: skip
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
        evidence = {
            "entity_confidence": entity_confidence(attached),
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
            # the canonical headline from the last Fact Merge, until the Researcher merges again
            headline=(evidence.get("merge") or {}).get("headline")
            or (sources[0].headline if sources else trigger.headline),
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

    # -- review queue (HLD §5.1.4) ------------------------------------------------------------------------
    async def apply_reviews(self) -> int:
        """Apply the decisions taken in the review queue, each as of now (a new cluster version available
        from the decision on): an approved LLM link is confirmed (entity confidence alias, the Researcher
        grades it again); a link made by hand processes the waiting item; a rejected link takes the item out
        of its cluster, and a cluster left with no item is retracted (direction 0). Approved aliases join the
        alias table from their approval time."""
        async with self._sessions() as s:
            rows = await review_repo.to_apply(s)
        reload = False
        for r in rows:
            try:
                await self._apply(r.id, r.kind, r.status, r.item_id, r.symbol, r.alias, tuple(r.candidates))
            except Exception:
                log.exception("review decision not applied", extra={"review_id": r.id, "alert": True})
                continue
            reload |= r.status == "approved" and r.add_alias
            self.stats[f"review_{r.status}"] += 1
        if reload:
            await self.reload_aliases()
        return len(rows)

    async def _apply(
        self, rid: int, kind: str, status: str, item_id: int | None, symbol: str | None, alias: str | None,
        candidates: tuple[str, ...],
    ) -> None:  # fmt: skip
        now = self._clock.now()
        published: tuple[int, int, str, list[str]] | None = None
        async with self._sessions.begin() as s:
            item = await s.get(NewsItem, item_id) if kind == "link" and item_id else None
            link = dict(item.link or {}) if item is not None else {}
            kind_was = item.dedup_kind if item is not None else None
            cid = item.cluster_id if item is not None else None
            clustered = cid is not None and kind_was != "dropped"
            if item is not None and status == "approved" and clustered:
                await repo.mark_item(s, item.id, link=link | {"confirmed": True})
                if kind_was in ATTACHED_KINDS:
                    published = await self._revise(s, cid, item, now)
            elif item is not None and status == "rejected" and clustered:
                gone = {"method": "llm_rejected", "symbols": [], "confirmed": False}
                await repo.mark_item(s, item.id, dedup_kind="dropped", link=link | gone)
                if kind_was in ATTACHED_KINDS:
                    published = await self._revise(s, cid, item, now)
            await review_repo.mark_applied(s, rid, now)
        if item is not None and status == "approved" and not clustered and symbol:
            vector = None
            try:
                vec = await self._embedder.embed([embed_text(item.headline, symbol, False)])
                vector = vec[0]
            except EmbedderUnavailable:
                self.stats["no_embedding"] += 1
            res = LinkResult((symbol,), "manual", matched=(alias,) if alias else (), candidates=candidates,
                             confirmed=True)  # fmt: skip
            await self._process(item, res, vector, avail=now)
        if published:
            await self._publish(*published, now)

    async def _revise(self, s: AsyncSession, cluster_id: int, item: NewsItem, now: datetime):
        """A new version after a review decision; a cluster with no item left is retracted."""
        cluster = await repo.get_cluster(s, cluster_id, for_update=True)
        attached = [i for i in await repo.cluster_items(s, cluster_id) if i.dedup_kind in ATTACHED_KINDS]
        if attached:
            v = await self._new_version(s, cluster, item, now)
        else:
            prev = await repo.latest_version(s, cluster_id)
            if prev is None:
                return None
            skip = {"cluster_id", "version", "available_at", "created_at", "evidence", "direction",
                    "evidence_grade", "trigger_item_id", "stage"}  # fmt: skip
            carried = {c.name: getattr(prev, c.name) for c in EventClusterVersion.__table__.columns
                       if c.name not in skip}  # fmt: skip
            ev = {k: v for k, v in (prev.evidence or {}).items() if k != "directions"}
            v = (await repo.add_version(
                s, cluster, available_at=max(now, prev.available_at), direction=0, evidence_grade="C",
                evidence=ev | {"entity_confidence": "rejected", "retracted": True}, trigger_item_id=item.id,
                stage="research", **carried,
            )).version  # fmt: skip
            cluster.research_pending = False
        return cluster.id, v, cluster.scope, list(cluster.symbols)

    async def suggest_round(self) -> int:
        """suggest_aliases (HLD §9.2) for universe stocks with no alias and stocks the LLM linked items to;
        suggestions go to the review queue, never into the table directly. A stock is asked at most once a
        week. Returns the number of suggestions queued."""
        if self._llm is None:
            return 0
        g = self._g
        now = self._clock.now()
        aliases = self._linker.aliases
        universe = await self._universe_for(now)
        async with self._sessions() as s:
            linked = await review_repo.linked_by_llm(s, now - timedelta(days=30), now)
            asked = await review_repo.suggested_since(s, now - timedelta(days=7), now)
            asked |= {x for x, t in self._asked.items() if now - t < timedelta(days=7)}
            targets = [x for x in sorted(universe) if x not in aliases.symbols]
            targets += [x for x in sorted(linked) if x in universe and x not in targets]
            targets = [x for x in targets if x not in asked][: g.suggest_aliases_per_round]
            names = {i.symbol: i.name for i in await market_repo.instruments(s, targets)}
        queued = 0
        for sym in targets:
            known = [n for n in [names.get(sym), *aliases.names.get(sym, [])] if n]
            _, found = await tasks.suggest_aliases(
                self._llm, symbol=sym, names=known, headlines=linked.get(sym, [])
            )
            async with self._sessions.begin() as s:
                for a in [a for a in found or [] if self._usable_alias(sym, a)]:
                    queued += await review_repo.queue_alias(s, symbol=sym, alias=a, now=now)
            self._asked[sym] = now  # the stock waits a week, with or without a suggestion
        self.stats["aliases_suggested"] += queued
        return queued

    def _usable_alias(self, symbol: str, alias: str) -> bool:
        """Not a generic word or group name alone, and not already an alias of this or another stock."""
        words = alias.split()
        if len(alias) < 3 or not words:
            return False
        if len(words) == 1 and (alias.lower() in GENERIC_WORDS or alias.lower() in alias_build.NOT_ALONE):
            return False
        hits = self._linker.aliases.match(alias)
        return not any(sym != symbol or a.lower() == alias.lower() for sym, a in hits)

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
