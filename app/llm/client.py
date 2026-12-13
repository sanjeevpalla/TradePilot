"""LLMClient (HLD §9.2). Every LLM call in TradePilot goes through ``LlmClient.run``.

- Structured output: the response must match the task's JSON schema (``output_config.format``) and is then
  validated with the task's pydantic model; anything else is stored as ``invalid``.
- Timeout per task (8 s on the live path), one retry by the SDK, no self-reported confidence.
- Every call is stored in ``llm_call``. An ``ok`` row for the same task, model, prompt version and input
  hash is reused, so a replay (or a rebuild) never calls the provider again; with ``replay_only`` nothing
  else is called at all.
- Off without an API key: ``run`` returns ``status="off"`` and the caller takes its fallback.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import LlmConfig, LlmTaskConfig
from app.llm import store

log = logging.getLogger("app.llm")

PROMPTS = Path(__file__).parent / "prompts"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@cache
def prompt(task: str, version: str) -> str:
    """Versioned prompt file ``prompts/<task>.<version>.md``; the version is in the config version."""
    return (PROMPTS / f"{task}.{version}.md").read_text(encoding="utf-8").strip()


@dataclass(frozen=True)
class LlmResult:
    status: str  # ok / off / error / timeout / refusal / invalid
    output: dict[str, Any] | None
    model: str
    prompt_version: str
    reused: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class LlmClient:
    def __init__(self, cfg: LlmConfig, sessions: async_sessionmaker[AsyncSession], api_key: str = ""):
        self._cfg = cfg
        self._sessions = sessions
        key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.live = bool(cfg.enabled and key and not cfg.replay_only)
        self.auth_failed = False  # the key was rejected: stop calling until the worker restarts
        self._client = None
        if self.live:
            import anthropic

            self._client = anthropic.AsyncAnthropic(api_key=key, max_retries=1)

    def task(self, name: str) -> LlmTaskConfig | None:
        return self._cfg.tasks.get(name)

    @property
    def enabled(self) -> bool:
        """Calls can be answered: live, or from the store in replay mode."""
        return self._cfg.enabled and (self.live or self._cfg.replay_only)

    async def run(
        self,
        task: str,
        payload: dict[str, Any],
        user_text: str,
        schema: dict[str, Any],
        model_cls: type[BaseModel],
    ) -> LlmResult:
        """``payload`` is what identifies the input (hashed and stored); ``user_text`` is rendered from it."""
        tc = self._cfg.tasks.get(task)
        if tc is None or not self._cfg.enabled:
            return LlmResult("off", None, tc.model if tc else "", tc.prompt_version if tc else "")
        h = store.input_hash({"payload": payload, "schema": schema})
        async with self._sessions() as s:
            hit = await store.find_ok(s, task, tc.model, tc.prompt_version, h)
        if hit is not None:
            return LlmResult("ok", hit.output, tc.model, tc.prompt_version, reused=True)
        if not self.live:
            return LlmResult("off", None, tc.model, tc.prompt_version)

        import anthropic

        t0 = time.monotonic()
        status, output, error, usage = "error", None, None, None
        try:
            params = dict(
                model=tc.model,
                max_tokens=tc.max_tokens,
                system=[{"type": "text", "text": prompt(task, tc.prompt_version),
                         "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user_text}],
                output_config={"effort": tc.effort, "format": {"type": "json_schema", "schema": schema}},
                timeout=tc.timeout_s,
            )  # fmt: skip
            if tc.fallbacks:  # a refusal is re-run server-side on a fallback model in the same call
                resp = await self._client.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks=tc.fallbacks
                )
            else:
                resp = await self._client.messages.create(**params)
            if resp.model != tc.model:
                log.info("LLM answer served by a fallback model", extra={"task": task, "model": resp.model})
            usage = resp.usage
            if resp.stop_reason == "refusal":
                status, error = "refusal", getattr(resp.stop_details, "category", None) or "refusal"
            elif resp.stop_reason == "max_tokens":
                status, error = "invalid", "max_tokens reached"
            else:
                text = next((b.text for b in resp.content if b.type == "text"), "")
                output = model_cls.model_validate(json.loads(text)).model_dump(mode="json")
                status = "ok"
        except (json.JSONDecodeError, ValidationError) as e:
            status, error = "invalid", str(e)[:500]
        except anthropic.APITimeoutError:
            status, error = "timeout", f"no answer in {tc.timeout_s} s"
        except anthropic.AuthenticationError:
            status, error = "error", "authentication failed: check the API key"
            log.error("LLM key rejected; LLM off until restart", extra={"task": task, "alert": True})
            self.live, self.auth_failed = False, True
        except anthropic.RateLimitError:
            status, error = "error", "rate limited"
        except anthropic.APIStatusError as e:
            status, error = "error", f"HTTP {e.status_code}: {e.message}"[:500]
        except anthropic.APIConnectionError as e:
            status, error = "error", f"connection: {e}"[:500]
        latency = int((time.monotonic() - t0) * 1000)

        tin = getattr(usage, "input_tokens", None)
        tout = getattr(usage, "output_tokens", None)
        cached = (getattr(usage, "cache_read_input_tokens", 0) or 0) + (
            getattr(usage, "cache_creation_input_tokens", 0) or 0
        )
        cost = None
        price = self._cfg.price_per_mtok.get(tc.model)
        if price and tin is not None and tout is not None:
            cost = round(((tin + cached) * price[0] + tout * price[1]) / 1e6, 6)
        try:
            async with self._sessions.begin() as s:
                await store.record(
                    s,
                    task=task,
                    model=tc.model,
                    prompt_version=tc.prompt_version,
                    input_hash=h,
                    input=payload,
                    output=output,
                    status=status,
                    error=error,
                    input_tokens=(tin + cached) if tin is not None else None,
                    output_tokens=tout,
                    cost_usd=cost,
                    latency_ms=latency,
                )
        except Exception:
            log.exception("llm_call not stored", extra={"task": task})
        if status != "ok":
            log.warning(
                "LLM call failed; fallback used", extra={"task": task, "status": status, "error": error}
            )
        return LlmResult(status, output, tc.model, tc.prompt_version, error=error)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
