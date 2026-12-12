"""Persist new items and announce them on the Redis stream ``news.raw`` (HLD §5.1.4, §8.3)."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.repos import news as news_repo
from app.ingest.types import RawItem

log = logging.getLogger(__name__)

STREAM = "news.raw"


class ItemStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], redis: Redis, stream_maxlen: int):
        self._sessions = sessions
        self._redis = redis
        self._maxlen = stream_maxlen

    async def save(self, items: Sequence[RawItem]) -> list[int]:
        if not items:
            return []
        async with self._sessions.begin() as session:
            inserted = await news_repo.insert_new(session, items)
        # Postgres is the system of record; the stream is a notification. If Redis is down the
        # item is still recorded and the gatekeeper's catch-up query (milestone 3) picks it up.
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                for id_, item in inserted:
                    pipe.xadd(
                        STREAM,
                        {
                            "id": id_,
                            "source": item.source,
                            "source_type": item.source_type,
                            "symbol": item.symbol or "",
                            "published_at": item.published_at.isoformat(),
                            "fetched_at": item.fetched_at.isoformat(),
                        },
                        maxlen=self._maxlen,
                        approximate=True,
                    )
                await pipe.execute()
        except Exception:
            log.warning(
                "news.raw publish failed; items are stored", extra={"count": len(inserted)}, exc_info=True
            )
        return [id_ for id_, _ in inserted]

    async def recent_keys(self, source: str, since) -> tuple[set[str], set[str]]:
        async with self._sessions() as session:
            return await news_repo.recent_keys(session, source, since)

    async def last_fetched_at(self, source: str):
        async with self._sessions() as session:
            return await news_repo.last_fetched_at(session, source)
