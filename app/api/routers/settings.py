"""Trader settings (sizing, limits, targets, entry window, safety) edited on the dashboard.

Stored over the config file and applied by the strategy worker from its next pipeline run; every change is
logged. Learned values (score cut-offs, stop distance, RSI limits...) change only through Proposals.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import SettingChangeOut, SettingOut, SettingsIn, SettingsOut, SettingsResetIn
from app.db.repos import learning as learning_repo
from app.db.repos import settings as repo
from app.learning import challenger as ch
from app.learning import overrides as ov

router = APIRouter(tags=["settings"], dependencies=[Depends(require_user)])


@router.get("/settings", response_model=SettingsOut)
async def get_settings(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> SettingsOut:
    eff = await ch.effective(session, st.cfg, st.loaded.version)
    base, now = ov.current_settings(st.cfg), ov.current_settings(eff.cfg)
    stored, when = await repo.current(session), await repo.updated(session)
    rows = [
        SettingOut(key=k, group=x.group, kind=x.kind, meaning=x.meaning, unit=x.unit, min=x.min, max=x.max,
                   choices=list(x.choices), file_value=base[k], value=now[k], overridden=k in stored,
                   updated_at=when.get(k))
        for k, x in ov.SETTINGS.items()
    ]  # fmt: skip
    hist = [SettingChangeOut.model_validate(h, from_attributes=True) for h in await repo.history(session)]
    return SettingsOut(base_version=st.loaded.version, effective_version=eff.version, settings=rows,
                       history=hist)  # fmt: skip


async def _save(st: AppState, session: AsyncSession, changes: dict[str, Any], note: str) -> SettingsOut:
    try:
        bad = [k for k in changes if k not in ov.SETTINGS]
        if bad:
            raise ValueError(f"{bad[0]} is not a setting")
        clean = ov.validate_settings({k: v for k, v in changes.items() if v is not None})
        file = ov.current_settings(st.cfg)
        # a value equal to the file's is no override: store nothing
        clean = {k: v for k, v in clean.items() if v != file[k]}
        resets = {k: None for k in changes if k not in clean}
        stored = await repo.current(session)
        new = {k: v for k, v in (stored | clean).items() if k not in resets}
        champ = await learning_repo.champion(session)
        learned = ov.learnable_part(champ.overrides or {}) if champ else {}
        ov.apply(st.cfg, new | learned)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    now = st.clock.now()
    await repo.save(session, clean | resets, note.strip() or "dashboard", now)
    await ch.ensure_version(session, st.loaded, new | learned)
    await session.commit()
    return await get_settings(st, session)


@router.put("/settings", response_model=SettingsOut)
async def put_settings(
    body: SettingsIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> SettingsOut:
    """Change settings (null: back to the config file); they run from the next pipeline run."""
    return await _save(st, session, dict(body.changes), body.note)


@router.post("/settings/reset", response_model=SettingsOut)
async def reset_settings(
    body: SettingsResetIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> SettingsOut:
    """Every setting back to the config file."""
    stored = await repo.current(session)
    return await _save(st, session, dict.fromkeys(stored), body.note)
