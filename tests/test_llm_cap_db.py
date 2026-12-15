"""Conviction cap while the LLM is down or the bias lacks the geo-risk flag (HLD §11), point in time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import delete

from app.db.models import LlmCall
from app.strategy.pipeline import conviction_cap
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

T = datetime(2001, 4, 4, 5, 0, tzinfo=UTC)  # 10:30 IST
HASH = "test_llm_cap"


def call(minutes_before: float, status: str, task: str = "extract_event") -> LlmCall:
    return LlmCall(task=task, model="test", prompt_version="v1", input_hash=f"{HASH}{minutes_before}",
                   input={}, status=status, ts=T - timedelta(minutes=minutes_before))  # fmt: skip


async def _cleanup(sm):
    async with sm.begin() as s:
        await s.execute(delete(LlmCall).where(LlmCall.input_hash.like(f"{HASH}%")))


async def test_cap_while_the_latest_call_failed(sessions, cfg):  # noqa: F811
    ok_bias = SimpleNamespace(geo_available=True)
    await _cleanup(sessions)
    try:
        async with sessions() as s:
            assert await conviction_cap(s, cfg, T, ok_bias) is None  # no call in the window
            assert await conviction_cap(s, cfg, T, None) is None
            no_geo = await conviction_cap(s, cfg, T, SimpleNamespace(geo_available=False))
            assert no_geo is not None and "geo-risk flag" in no_geo
        async with sessions.begin() as s:
            s.add_all([call(40, "timeout"), call(12, "ok"), call(5, "timeout")])
        async with sessions() as s:
            assert await conviction_cap(s, cfg, T, ok_bias) == "LLM down: extract_event timeout at 10:25"
            # before the failure, the latest call had succeeded
            assert await conviction_cap(s, cfg, T - timedelta(minutes=6), ok_bias) is None
            # 30 minutes on with no call: the outage is no longer assumed
            assert await conviction_cap(s, cfg, T + timedelta(minutes=26), ok_bias) is None
            # the LLM switched off by choice is not an outage
            off = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"enabled": False})})
            assert await conviction_cap(s, off, T, ok_bias) is None
        async with sessions.begin() as s:
            s.add_all([call(2, "ok", "flag_geo_risk"), call(1, "invalid")])  # bad output: not an outage
        async with sessions() as s:
            assert await conviction_cap(s, cfg, T, ok_bias) is None
    finally:
        await _cleanup(sessions)
