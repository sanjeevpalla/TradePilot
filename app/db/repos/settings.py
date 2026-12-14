"""Trader settings (``learning.overrides.SETTINGS``): the current values and their change log."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Setting, SettingChange


async def current(session: AsyncSession) -> dict[str, Any]:
    rows = await session.scalars(select(Setting).order_by(Setting.key))
    return {r.key: r.value for r in rows}


async def updated(session: AsyncSession) -> dict[str, datetime]:
    rows = await session.scalars(select(Setting))
    return {r.key: r.updated_at for r in rows}


async def save(session: AsyncSession, changes: dict[str, Any], note: str, now: datetime) -> list[str]:
    """Apply ``changes`` (key -> value, or None for back to the config file); logs each real change and
    returns the keys that changed."""
    have = await current(session)
    changed = []
    for key, value in sorted(changes.items()):
        old = have.get(key)
        if old == value:
            continue
        if value is None:
            await session.execute(delete(Setting).where(Setting.key == key))
        else:
            row = await session.get(Setting, key)
            if row is None:
                session.add(Setting(key=key, value=value, updated_at=now))
            else:
                row.value, row.updated_at = value, now
        session.add(SettingChange(ts=now, key=key, old=old, new=value, note=note))
        changed.append(key)
    await session.flush()
    return changed


async def history(session: AsyncSession, limit: int = 100) -> list[SettingChange]:
    stmt = select(SettingChange).order_by(SettingChange.ts.desc(), SettingChange.id.desc()).limit(limit)
    return list((await session.scalars(stmt)).all())


__all__ = ["current", "history", "save", "updated"]
