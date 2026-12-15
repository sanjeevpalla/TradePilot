"""Redis stream helpers."""

from __future__ import annotations

from redis.asyncio import Redis


async def stream_tail(redis: Redis, stream: str) -> str:
    """Id of the stream's newest entry ("0-0" when empty), to start an XREAD loop from.

    Unlike "$", which Redis resolves afresh on every call, a fixed id keeps the reader's place: events
    published while the loop is not inside XREAD (running a pipeline, backing off after an error) are read
    on the next call instead of being lost."""
    try:
        last = await redis.xrevrange(stream, count=1)
    except Exception:
        return "$"
    return last[0][0] if last else "0-0"


__all__ = ["stream_tail"]
