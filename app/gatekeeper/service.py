"""Public read interface of the gatekeeper module (HLD §3.3 rule 3).

Pipeline reads go through ``clusters_as_of`` (point in time, HLD §5.1.6); the other functions serve the
dashboard and show everything stored.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EventCluster, EventClusterVersion, NewsItem
from app.db.repos import clusters as repo
from app.gatekeeper.engine import UNMAPPED_KEY
from app.gatekeeper.worker import HEARTBEAT_KEY

HEARTBEAT_STALE_S = 60


async def clusters_as_of(
    session: AsyncSession,
    t: datetime,
    *,
    since: datetime | None = None,
    symbol: str | None = None,
    scope: str | None = None,
) -> list[tuple[EventCluster, EventClusterVersion]]:
    """Each cluster's latest version available at ``t`` (optionally only versions from ``since`` on)."""
    return await repo.versions_as_of(session, t, since=since, symbol=symbol, scope=scope)


async def list_events(
    session: AsyncSession, **filters: Any
) -> list[tuple[EventCluster, EventClusterVersion]]:
    return await repo.list_clusters(session, **filters)


async def event_detail(
    session: AsyncSession, cluster_id: int
) -> tuple[EventCluster, list[EventClusterVersion], list[NewsItem]] | None:
    versions = await repo.cluster_versions(session, cluster_id)
    if not versions:
        return None
    items = await repo.cluster_items(session, cluster_id)
    return await repo.get_cluster(session, cluster_id), versions, items


async def status(session: AsyncSession, redis: Redis, now: datetime) -> dict[str, Any]:
    st = await repo.dedup_stats(session, now - timedelta(hours=24))
    beat = await redis.get(HEARTBEAT_KEY)
    beat_at = datetime.fromtimestamp(int(beat), now.tzinfo) if beat else None
    unmapped = await redis.hgetall(UNMAPPED_KEY)
    running = beat_at is not None and (now - beat_at).total_seconds() < HEARTBEAT_STALE_S
    return {
        "status": "ok" if running else ("down" if beat_at else "unknown"),
        "heartbeat_at": beat_at,
        "backlog": st["backlog"],
        "last_processed_at": st["last_processed_at"],
        "by_kind_24h": st["by_kind"],
        "by_link_24h": st["by_link"],
        "unmapped_categories": {k: int(v) for k, v in sorted(unmapped.items(), key=lambda kv: -int(kv[1]))},
    }
