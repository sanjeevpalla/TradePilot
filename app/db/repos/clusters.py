"""Gatekeeper repository: the work queue on news_item, event clusters and their append-only versions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, literal_column, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pit import as_of
from app.db.models import EventCluster, EventClusterVersion, NewsItem

PRIMARY = ("filing", "policy")  # exchange filings and regulator releases: events in themselves
TEST_PREFIX = "test_"  # integration tests' sources: processed only by the tests themselves


async def unprocessed(session: AsyncSession, limit: int, source_prefix: str | None = None) -> list[NewsItem]:
    """Items the gatekeeper has not processed yet, in arrival order (the work queue)."""
    stmt = select(NewsItem).where(NewsItem.processed_at.is_(None)).order_by(NewsItem.id).limit(limit)
    if source_prefix:
        stmt = stmt.where(NewsItem.source.startswith(source_prefix, autoescape=True))
    else:
        stmt = stmt.where(~NewsItem.source.startswith(TEST_PREFIX, autoescape=True))
    return list((await session.scalars(stmt)).all())


async def count_unprocessed(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).where(NewsItem.processed_at.is_(None))) or 0


async def find_exact(
    session: AsyncSession,
    *,
    url_hash: str | None,
    content_hash: str | None,
    since: datetime,
    until: datetime,
) -> tuple[int, int] | None:
    """Earliest clustered item fetched in [since, until] with the same canonical URL or the same headline
    (headlines only between non-primary items). Returns (item id, cluster id)."""
    conds = []
    if url_hash:
        conds.append(NewsItem.url_hash == url_hash)
    if content_hash:
        conds.append(and_(NewsItem.content_hash == content_hash, NewsItem.source_type.not_in(PRIMARY)))
    if not conds:
        return None
    stmt = (
        select(NewsItem.id, NewsItem.cluster_id)
        .where(or_(*conds), NewsItem.cluster_id.is_not(None))
        .where(NewsItem.fetched_at >= since, NewsItem.fetched_at <= until)
        .order_by(NewsItem.fetched_at, NewsItem.id)
        .limit(1)
    )
    row = (await session.execute(stmt)).first()
    return (row.id, row.cluster_id) if row else None


async def recent_clustered(session: AsyncSession, since: datetime) -> list[Any]:
    """Clustered non-primary items fetched since ``since``: seeds the near-duplicate window at start."""
    stmt = (
        select(NewsItem.id, NewsItem.cluster_id, NewsItem.headline, NewsItem.fetched_at)
        .where(NewsItem.cluster_id.is_not(None), NewsItem.source_type.not_in(PRIMARY))
        .where(NewsItem.fetched_at >= since)
        .order_by(NewsItem.fetched_at, NewsItem.id)
    )
    return list((await session.execute(stmt)).all())


async def semantic_match(
    session: AsyncSession,
    vector: Sequence[float],
    *,
    symbols: Sequence[str],
    macro: bool,
    since: datetime,
    until: datetime,
    skip_primary_clusters: bool,
) -> tuple[int, float] | None:
    """Most similar clustered item (cosine) in a cluster with an overlapping ticker (or a macro cluster for a
    macro item) and an item fetched in [since, until]. Returns (cluster id, cosine similarity)."""
    dist = NewsItem.embedding.cosine_distance(list(vector))
    stmt = (
        select(NewsItem.cluster_id, (1 - dist).label("sim"))
        .join(EventCluster, EventCluster.id == NewsItem.cluster_id)
        .where(NewsItem.embedding.is_not(None))
        .where(NewsItem.fetched_at >= since, NewsItem.fetched_at <= until)
        .order_by(dist)
        .limit(1)
    )
    if macro:
        stmt = stmt.where(EventCluster.scope == "macro")
    else:
        stmt = stmt.where(EventCluster.scope == "stock", EventCluster.symbols.overlap(list(symbols)))
    if skip_primary_clusters:
        stmt = stmt.where(EventCluster.has_primary.is_(False))
    row = (await session.execute(stmt)).first()
    return (row.cluster_id, float(row.sim)) if row else None


async def mark_item(session: AsyncSession, item_id: int, **values: Any) -> None:
    await session.execute(update(NewsItem).where(NewsItem.id == item_id).values(**values))


async def create_cluster(session: AsyncSession, **values: Any) -> int:
    c = EventCluster(latest_version=0, **values)
    session.add(c)
    await session.flush()
    return c.id


async def get_cluster(session: AsyncSession, cluster_id: int, *, for_update: bool = False) -> EventCluster:
    stmt = select(EventCluster).where(EventCluster.id == cluster_id)
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.scalars(stmt)).one()


async def cluster_items(session: AsyncSession, cluster_id: int) -> list[NewsItem]:
    stmt = (
        select(NewsItem).where(NewsItem.cluster_id == cluster_id).order_by(NewsItem.fetched_at, NewsItem.id)
    )
    return list((await session.scalars(stmt)).all())


async def latest_version(session: AsyncSession, cluster_id: int) -> EventClusterVersion | None:
    stmt = (
        select(EventClusterVersion)
        .where(EventClusterVersion.cluster_id == cluster_id)
        .order_by(EventClusterVersion.version.desc())
        .limit(1)
    )
    return (await session.scalars(stmt)).first()


async def add_version(session: AsyncSession, cluster: EventCluster, **values: Any) -> EventClusterVersion:
    v = EventClusterVersion(cluster_id=cluster.id, version=cluster.latest_version + 1, **values)
    session.add(v)
    cluster.latest_version = v.version
    await session.flush()
    return v


async def versions_as_of(
    session: AsyncSession,
    t: datetime,
    *,
    since: datetime | None = None,
    symbol: str | None = None,
    scope: str | None = None,
) -> list[tuple[EventCluster, EventClusterVersion]]:
    """Point-in-time read (HLD §5.1.6): for each cluster, its latest version available at t."""
    latest = as_of(
        select(EventClusterVersion.cluster_id, func.max(EventClusterVersion.version).label("v")),
        EventClusterVersion.available_at,
        t,
    ).group_by(EventClusterVersion.cluster_id)
    if since is not None:
        latest = latest.where(EventClusterVersion.available_at >= since)
    sub = latest.subquery()
    stmt = (
        select(EventCluster, EventClusterVersion)
        .join(sub, sub.c.cluster_id == EventCluster.id)
        .join(
            EventClusterVersion,
            and_(EventClusterVersion.cluster_id == sub.c.cluster_id, EventClusterVersion.version == sub.c.v),
        )
        .order_by(EventCluster.first_available_at)
    )
    if symbol is not None:
        stmt = stmt.where(EventCluster.symbols.contains([symbol]))
    if scope is not None:
        stmt = stmt.where(EventCluster.scope == scope)
    return [(c, v) for c, v in (await session.execute(stmt)).all()]


async def list_clusters(
    session: AsyncSession,
    *,
    symbol: str | None = None,
    scope: str | None = None,
    event_type: str | None = None,
    material_only: bool = False,
    before_id: int | None = None,
    limit: int = 50,
) -> list[tuple[EventCluster, EventClusterVersion]]:
    """Latest published first, with the latest version, keyset-paged after the event ``before_id``.
    Dashboard only (no as_of filter)."""
    stmt = (
        select(EventCluster, EventClusterVersion)
        .join(
            EventClusterVersion,
            and_(
                EventClusterVersion.cluster_id == EventCluster.id,
                EventClusterVersion.version == EventCluster.latest_version,
            ),
        )
        .order_by(EventCluster.first_seen.desc(), EventCluster.id.desc())
        .limit(limit)
    )
    if symbol:
        stmt = stmt.where(EventCluster.symbols.contains([symbol]))
    if scope:
        stmt = stmt.where(EventCluster.scope == scope)
    if event_type:
        stmt = stmt.where(EventClusterVersion.event_type == event_type)
    if material_only:
        stmt = stmt.where(EventClusterVersion.materiality > 0)
    if before_id:
        cur = select(EventCluster.first_seen, EventCluster.id).where(EventCluster.id == before_id).subquery()
        stmt = stmt.where(tuple_(EventCluster.first_seen, EventCluster.id) < select(cur).scalar_subquery())
    return [(c, v) for c, v in (await session.execute(stmt)).all()]


async def cluster_versions(session: AsyncSession, cluster_id: int) -> list[EventClusterVersion]:
    stmt = (
        select(EventClusterVersion)
        .where(EventClusterVersion.cluster_id == cluster_id)
        .order_by(EventClusterVersion.version)
    )
    return list((await session.scalars(stmt)).all())


async def dedup_stats(session: AsyncSession, since: datetime) -> dict[str, Any]:
    """Counts for the System page: items by dedup kind and link method since ``since``, backlog size."""
    kinds = dict(
        (
            await session.execute(
                select(NewsItem.dedup_kind, func.count())
                .where(NewsItem.processed_at >= since, NewsItem.dedup_kind.is_not(None))
                .group_by(NewsItem.dedup_kind)
            )
        ).all()
    )
    method = NewsItem.link.op("->>")(literal_column("'method'"))  # literal: one expression in GROUP BY
    methods = dict(
        (
            await session.execute(
                select(method, func.count())
                .where(NewsItem.processed_at >= since, method.is_not(None))
                .group_by(method)
            )
        ).all()
    )
    last = await session.scalar(select(func.max(NewsItem.processed_at)))
    return {
        "by_kind": kinds,
        "by_link": methods,
        "backlog": await count_unprocessed(session),
        "last_processed_at": last,
    }


async def reset_since(session: AsyncSession, since: datetime) -> int:
    """For a rebuild: forget the gatekeeper's work on items fetched since ``since``. Clusters whose first item
    falls in the range are deleted with their versions; items go back to the queue."""
    ids = select(NewsItem.cluster_id).where(NewsItem.fetched_at >= since, NewsItem.cluster_id.is_not(None))
    first = (
        select(NewsItem.cluster_id)
        .where(NewsItem.cluster_id.is_not(None))
        .group_by(NewsItem.cluster_id)
        .having(func.min(NewsItem.fetched_at) >= since)
    )
    # Clusters that started before the range keep their identity; their later versions are dropped too.
    await session.execute(
        EventClusterVersion.__table__.delete().where(
            EventClusterVersion.cluster_id.in_(ids), EventClusterVersion.available_at >= since
        )
    )
    await session.execute(EventCluster.__table__.delete().where(EventCluster.id.in_(first)))
    res = await session.execute(
        update(NewsItem)
        .where(NewsItem.fetched_at >= since)
        .values(processed_at=None, available_at=None, cluster_id=None, dedup_kind=None, link=None)
    )
    # Re-point surviving clusters at their latest remaining version.
    await session.execute(
        update(EventCluster).values(
            latest_version=select(func.coalesce(func.max(EventClusterVersion.version), 0))
            .where(EventClusterVersion.cluster_id == EventCluster.id)
            .scalar_subquery()
        )
    )
    return res.rowcount or 0


# --- Researcher (milestone 5) -------------------------------------------------------------------------

ASSESSMENT_FIELDS = ("direction", "novelty", "facts", "facts_dropped", "model_agreement", "evidence_grade",
                     "pre_cutoff")  # fmt: skip
ASSESSMENT_EVIDENCE = (
    "directions",
    "finbert",
    "llm",
    "fact_check",
    "direction_accuracy",
    "novelty_repeat_of",
    "xbrl",
    "merge",
)


async def research_pending(session: AsyncSession, limit: int, include_test: bool = False) -> list[int]:
    """Clusters whose latest version has not been assessed, oldest first."""
    stmt = (
        select(EventCluster.id)
        .where(EventCluster.research_pending)
        .order_by(EventCluster.first_available_at, EventCluster.id)
        .limit(limit)
    )
    if not include_test:  # integration tests' clusters (items from test_ sources) are left to the tests
        test_ids = select(NewsItem.cluster_id).where(
            NewsItem.source.startswith(TEST_PREFIX), NewsItem.cluster_id.is_not(None)
        )
        stmt = stmt.where(EventCluster.id.not_in(test_ids))
    return list((await session.scalars(stmt)).all())


async def count_research_pending(session: AsyncSession) -> int:
    return (await session.scalar(select(func.count()).where(EventCluster.research_pending))) or 0


async def earlier_similar(
    session: AsyncSession, cluster_id: int, symbols: Sequence[str], event_type: str, start: datetime,
    end: datetime,
) -> int | None:  # fmt: skip
    """An earlier cluster on one of these symbols with the same event type, first seen in [start, end)."""
    if not symbols:
        return None
    sub = (
        select(EventClusterVersion.cluster_id).where(EventClusterVersion.event_type == event_type).distinct()
    )
    stmt = (
        select(EventCluster.id)
        .where(
            EventCluster.id != cluster_id,
            EventCluster.symbols.overlap(list(symbols)),
            EventCluster.first_seen >= start,
            EventCluster.first_seen < end,
            EventCluster.id.in_(sub),
        )
        .order_by(EventCluster.first_seen.desc())
        .limit(1)
    )
    return (await session.scalars(stmt)).first()


async def research_stats(session: AsyncSession, since: datetime) -> dict[str, Any]:
    v = EventClusterVersion
    rows = (
        await session.execute(
            select(v.evidence_grade, v.direction, func.count())
            .where(v.stage == "research", v.created_at >= since)
            .group_by(v.evidence_grade, v.direction)
        )
    ).all()
    by_grade: dict[str, int] = {}
    by_direction: dict[str, int] = {}
    for g, d, n in rows:
        by_grade[g or "none"] = by_grade.get(g or "none", 0) + n
        key = {1: "positive", -1: "negative", 0: "neutral"}.get(d, "none")
        by_direction[key] = by_direction.get(key, 0) + n
    last = await session.scalar(select(func.max(v.created_at)).where(v.stage == "research"))
    return {"by_grade": by_grade, "by_direction": by_direction, "last_assessed_at": last,
            "pending": await count_research_pending(session)}  # fmt: skip
