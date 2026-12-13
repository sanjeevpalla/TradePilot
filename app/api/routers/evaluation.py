"""Evaluation set (HLD §10.2), evidence calibration (§5.3.1) and the alpha-decay study (§10.0)."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import (
    EvalLabelOut,
    EvalQueueItem,
    EventTypeOut,
    LabelFix,
    LabelIn,
    LabelResult,
    SystemReading,
)
from app.db.models import EvalLabel
from app.evaluation import service

router = APIRouter(prefix="/eval", tags=["evaluation"], dependencies=[Depends(require_user)])
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _out(lb: EvalLabel) -> EvalLabelOut:
    return EvalLabelOut.model_validate(lb, from_attributes=True)


@router.get("/event-types", response_model=list[EventTypeOut])
async def event_types(st: AppState = Depends(state)) -> list[EventTypeOut]:
    return [EventTypeOut(key=k, description=v.description) for k, v in st.cfg.event_types.items()]


@router.get("/queue", response_model=list[EvalQueueItem])
async def label_queue(
    n: int = Query(10, ge=1, le=50), st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> list[EvalQueueItem]:
    """Unlabelled researched stock clusters, spread over source tier and event type. Blind: the system's
    reading is shown only after the label is saved."""
    return [EvalQueueItem(**x) for x in await service.queue(session, st.cfg, st.clock.now(), n)]


@router.post("/labels", status_code=201, response_model=LabelResult)
async def add_label(
    body: LabelIn, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> LabelResult:
    try:
        lb, reading = await service.add_label(session, st.cfg, **body.model_dump(), now=st.clock.now())
        await session.commit()
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except IntegrityError as e:
        raise HTTPException(409, "this cluster and stock is already labelled") from e
    return LabelResult(label=_out(lb), system=SystemReading(**reading))


@router.get("/second-pass", response_model=list[LabelResult])
async def second_pass(session: AsyncSession = Depends(db)) -> list[LabelResult]:
    """Labels that disagree with the system, waiting for a second look (the reading is shown now)."""
    return [
        LabelResult(label=_out(lb), system=SystemReading(**r)) for lb, r in await service.second_pass(session)
    ]


@router.put("/labels/{label_id}/second-pass", response_model=EvalLabelOut)
async def confirm(
    label_id: int, body: LabelFix, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> EvalLabelOut:
    """Confirm the label (same values) or correct it; either closes the second pass."""
    try:
        lb = await service.confirm_second_pass(session, st.cfg, label_id, st.clock.now(), **body.model_dump())
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await session.commit()
    return _out(lb)


@router.get("/labels", response_model=list[EvalLabelOut])
async def labels(
    limit: int = Query(100, ge=1, le=1000), session: AsyncSession = Depends(db)
) -> list[EvalLabelOut]:
    rows = (await session.scalars(select(EvalLabel).order_by(EvalLabel.id.desc()).limit(limit))).all()
    return [_out(r) for r in rows]


@router.get("/export", response_class=PlainTextResponse)
async def export(session: AsyncSession = Depends(db)) -> PlainTextResponse:
    """The labelled set as JSON lines, for eval/datasets/labels.jsonl."""
    rows = (await session.scalars(select(EvalLabel).order_by(EvalLabel.id))).all()
    keys = ("cluster_id", "version", "symbol", "headline", "source_tier", "direction", "event_type",
            "materiality", "true_symbol", "notes", "labelled_at", "second_pass_at")  # fmt: skip
    text = "".join(
        json.dumps({k: getattr(r, k) for k in keys}, default=str, ensure_ascii=False) + "\n" for r in rows
    )
    return PlainTextResponse(text, media_type="application/x-ndjson")


@router.get("/report")
async def report(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> dict:
    """Accuracy against the labels and targets, LLM and FinBERT apart, and the calibration table in use."""
    return await service.report(session, st.cfg, st.clock.now())


@router.post("/calibration")
async def rebuild(st: AppState = Depends(state), session: AsyncSession = Depends(db)) -> dict:
    """Rebuild the evidence calibration table now (the Researcher picks it up within its refresh time)."""
    n = await service.rebuild_calibration(session, st.clock.now())
    await session.commit()
    return {"cells": n}


@router.get("/alpha-decay")
async def alpha_decay(
    month: str | None = Query(None, description="YYYY-MM; default: the latest studied"),
    st: AppState = Depends(state),
    session: AsyncSession = Depends(db),
) -> dict:
    if month is not None and not MONTH.match(month):
        raise HTTPException(422, "month must be YYYY-MM")
    return await service.alpha_report(session, st.cfg, month)


@router.post("/alpha-decay")
async def run_alpha_decay(
    month: str = Query(..., description="YYYY-MM"), st: AppState = Depends(state)
) -> dict:
    """Run the study for a month now (it also runs by itself after each month ends)."""
    if not MONTH.match(month):
        raise HTTPException(422, "month must be YYYY-MM")
    return await service.run_alpha_decay(st.sessions, st.cfg, month, st.clock.now())
