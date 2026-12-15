"""Stream reader start position, against the local Redis; skipped when it is not reachable."""

from __future__ import annotations

import uuid

import pytest
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.streams import stream_tail


@pytest.fixture
async def redis():
    r = Redis.from_url(Settings().redis_url, decode_responses=True)
    try:
        await r.ping()
    except Exception:
        await r.aclose()
        pytest.skip("Redis not reachable")
    yield r
    await r.aclose()


async def test_tail_keeps_events_published_between_reads(redis):
    stream = f"test_stream:{uuid.uuid4().hex}"
    try:
        assert await stream_tail(redis, stream) == "0-0"  # empty stream: read from the start
        await redis.xadd(stream, {"n": "old"})
        last = await stream_tail(redis, stream)
        # published while the reader is away (not inside XREAD): "$" would miss it, the tail id does not
        await redis.xadd(stream, {"n": "new"})
        res = await redis.xread({stream: last}, block=100)
        assert [f["n"] for _, f in res[0][1]] == ["new"]
    finally:
        await redis.delete(stream)
