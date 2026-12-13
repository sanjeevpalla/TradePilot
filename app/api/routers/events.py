"""Event clusters from the gatekeeper (HLD §5.2): the dashboard's view of what the pipeline will score."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db, require_user
from app.api.routers.news import news_out
from app.api.schemas import EventDetail, EventOut, EventPage, EventVersionOut
from app.gatekeeper import service as gatekeeper

router = APIRouter(prefix="/events", tags=["events"], dependencies=[Depends(require_user)])


def _version(v) -> EventVersionOut:
    return EventVersionOut(
        version=v.version,
        available_at=v.available_at,
        headline=v.headline,
        event_type=v.event_type,
        event_type_origin=v.event_type_origin,
        direction=v.direction,
        materiality=v.materiality,
        novelty=v.novelty,
        credibility_max=v.credibility_max,
        source_tier=v.source_tier,
        source_count=v.source_count,
        item_count=v.item_count,
        evidence_grade=v.evidence_grade,
        evidence=v.evidence or {},
        stage=v.stage,
        facts=v.facts,
        facts_dropped=v.facts_dropped or 0,
        model_agreement=v.model_agreement,
    )


def _event(c, latest) -> dict:
    return {
        "id": c.id,
        "scope": c.scope,
        "symbols": list(c.symbols),
        "first_seen": c.first_seen,
        "first_available_at": c.first_available_at,
        "last_item_at": c.last_item_at,
        "has_primary": c.has_primary,
        "held": c.held,
        "latest": _version(latest),
    }


@router.get("", response_model=EventPage)
async def list_events(
    session: AsyncSession = Depends(db),
    symbol: str | None = Query(None, max_length=32),
    scope: str | None = Query(None, pattern="^(stock|macro)$"),
    event_type: str | None = Query(None, max_length=24),
    material_only: bool = False,
    before_id: int | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> EventPage:
    rows = await gatekeeper.list_events(
        session, symbol=symbol, scope=scope, event_type=event_type, material_only=material_only,
        before_id=before_id, limit=limit,
    )  # fmt: skip
    return EventPage(
        items=[EventOut(**_event(c, v)) for c, v in rows],
        next_before_id=rows[-1][0].id if len(rows) == limit else None,
    )


@router.get("/{cluster_id}", response_model=EventDetail)
async def get_event(cluster_id: int, session: AsyncSession = Depends(db)) -> EventDetail:
    found = await gatekeeper.event_detail(session, cluster_id)
    if found is None:
        raise HTTPException(404, f"event {cluster_id} not found")
    c, versions, items = found
    return EventDetail(
        **_event(c, versions[-1]),
        versions=[_version(v) for v in versions],
        items=[news_out(i) for i in items],
    )
