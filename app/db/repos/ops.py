"""Ingestor run log (heartbeat): downtime between runs is what the outage recovery covers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import IngestRun


async def start_run(session: AsyncSession, now: datetime) -> int:
    run = IngestRun(started_at=now, last_seen_at=now, stopped_cleanly=False)
    session.add(run)
    await session.flush()
    return run.id


async def beat(session: AsyncSession, run_id: int, now: datetime, clean: bool = False) -> None:
    values: dict = {"last_seen_at": now}
    if clean:
        values["stopped_cleanly"] = True
    await session.execute(update(IngestRun).where(IngestRun.id == run_id).values(**values))


@dataclass(frozen=True)
class Downtime:
    start: datetime  # last heartbeat of the earlier run
    end: datetime  # start of the next run
    clean_stop: bool  # the earlier run was stopped on purpose (restart, shutdown)

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


async def downtimes(session: AsyncSession, limit: int = 20, min_gap_s: float = 120) -> list[Downtime]:
    """Gaps between consecutive ingestor runs, newest first. A run beats every 30 s, so a gap of
    more than ``min_gap_s`` means nothing was recording."""
    runs = list(
        (
            await session.scalars(select(IngestRun).order_by(IngestRun.started_at.desc()).limit(limit * 4))
        ).all()
    )
    out = []
    for newer, older in zip(runs, runs[1:], strict=False):
        if newer.started_at - older.last_seen_at > timedelta(seconds=min_gap_s):
            out.append(Downtime(older.last_seen_at, newer.started_at, older.stopped_cleanly))
    return out[:limit]


async def current_run(session: AsyncSession) -> IngestRun | None:
    return await session.scalar(select(IngestRun).order_by(IngestRun.started_at.desc()).limit(1))
