"""Repositories for config_version and trading_calendar."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ConfigVersion, TradingCalendar


async def ensure_config_version(session: AsyncSession, version: str, yaml_text: str) -> None:
    await session.execute(
        pg_insert(ConfigVersion).values(version=version, yaml=yaml_text).on_conflict_do_nothing()
    )


async def upsert_calendar(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    stmt = pg_insert(TradingCalendar).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["date", "segment"],
        set_={
            c: stmt.excluded[c] for c in ("is_holiday", "session_type", "description", "source", "fetched_at")
        },
    )
    await session.execute(stmt)


async def holidays(session: AsyncSession, segment: str) -> list[date]:
    rows = await session.scalars(
        select(TradingCalendar.date).where(TradingCalendar.segment == segment, TradingCalendar.is_holiday)
    )
    return list(rows.all())
