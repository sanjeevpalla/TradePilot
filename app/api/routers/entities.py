"""Entity review queue (HLD §5.1.4): confirm or reject LLM entity links, link items the LLM could not, and
approve aliases suggested by the LLM. Decisions are applied by the gatekeeper within ``review_poll_s``, as
of the decision time; nothing here changes a cluster directly."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppState, db, require_user, state
from app.api.schemas import ApprovedAliasOut, EntityDecision, EntityItemOut, EntityReviewOut, EntityReviewsOut
from app.db.models import EntityReview, NewsItem
from app.db.repos import entities as repo
from app.db.repos import market as market_repo
from app.gatekeeper.entities import clean_alias

router = APIRouter(tags=["entities"], dependencies=[Depends(require_user)])


async def _out(session: AsyncSession, rows) -> list[EntityReviewOut]:
    syms = sorted({x for r, _ in rows for x in [r.symbol, *r.candidates] if x})
    names = {i.symbol: i.name for i in await market_repo.instruments(session, syms) if i.name}
    out = []
    for r, item in rows:
        mine = {x: names[x] for x in [r.symbol, *r.candidates] if x and x in names}
        out.append(EntityReviewOut(
            id=r.id, kind=r.kind, method=r.method, status=r.status, symbol=r.symbol, candidates=r.candidates,
            alias=r.alias, add_alias=r.add_alias, created_at=r.created_at, decided_at=r.decided_at,
            applied_at=r.applied_at, names=mine,
            item=EntityItemOut.model_validate(item, from_attributes=True) if item is not None else None,
        ))  # fmt: skip
    return out


@router.get("/entities/reviews", response_model=EntityReviewsOut)
async def reviews(
    pending: bool = Query(
        True, description="Waiting for a decision (oldest first), else decided (newest first)"
    ),
    limit: int = Query(200, ge=1, le=1000),
    session: AsyncSession = Depends(db),
) -> EntityReviewsOut:
    rows = await repo.reviews(session, pending=pending, limit=limit)
    return EntityReviewsOut(pending=await repo.count_pending(session), reviews=await _out(session, rows))


@router.post("/entities/reviews/{review_id}", response_model=EntityReviewOut)
async def decide(
    review_id: int, body: EntityDecision, st: AppState = Depends(state), session: AsyncSession = Depends(db)
) -> EntityReviewOut:
    r = await session.get(EntityReview, review_id, with_for_update=True)
    if r is None:
        raise HTTPException(404, "review not found")
    if r.status != "pending":
        raise HTTPException(409, f"already {r.status}")
    alias = clean_alias(body.alias) if body.alias is not None else r.alias
    if body.decision == "approve":
        if r.kind == "link":
            sym = body.symbol or r.symbol
            if r.method == "llm" and sym != r.symbol:
                raise HTTPException(422, "an LLM link is approved or rejected as it is; reject it to unlink")
            if sym is None or (r.method != "llm" and sym not in r.candidates):
                raise HTTPException(422, "choose the symbol from the candidates")
            r.symbol = sym
            r.add_alias = body.add_alias
        else:
            r.add_alias = True
        if r.add_alias and (not alias or len(alias) < 3):
            raise HTTPException(422, "an alias needs at least 3 characters")
        r.alias = alias
    r.status = "approved" if body.decision == "approve" else "rejected"
    r.decided_at = st.clock.now()
    await session.commit()
    item = None
    if r.item_id is not None:
        item = await session.get(NewsItem, r.item_id)
    return (await _out(session, [(r, item)]))[0]


@router.get("/entities/aliases", response_model=list[ApprovedAliasOut])
async def approved(session: AsyncSession = Depends(db)) -> list[ApprovedAliasOut]:
    """Aliases approved in the queue: in use from their approval time; copy them into config/aliases.yaml
    when it is next edited by hand."""
    rows = await repo.approved_aliases(session)
    return [ApprovedAliasOut(symbol=s, alias=a, approved_at=t) for s, a, t in sorted(rows)]
