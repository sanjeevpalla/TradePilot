"""llm_call store (HLD §9.2): reuse of an ``ok`` output for the same task, model, prompt and input."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LlmCall


def input_hash(payload: dict[str, Any]) -> str:
    canon = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


async def find_ok(
    session: AsyncSession, task: str, model: str, prompt_version: str, h: str
) -> LlmCall | None:
    stmt = select(LlmCall).where(
        LlmCall.task == task,
        LlmCall.model == model,
        LlmCall.prompt_version == prompt_version,
        LlmCall.input_hash == h,
        LlmCall.status == "ok",
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def record(session: AsyncSession, **values: Any) -> None:
    stmt = insert(LlmCall).values(**values)
    if values.get("status") == "ok":  # two workers racing on the same input: keep the first
        # The predicate is SQL, not a bound parameter: Postgres matches a parameter to the partial index
        # ux_llm_call_reuse only under a custom plan, so from a prepared statement's 6th run on a connection
        # (the generic plan) every insert failed with "no unique or exclusion constraint matching".
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["task", "model", "prompt_version", "input_hash"],
            index_where=text("status = 'ok'"),
        )
    await session.execute(stmt)
