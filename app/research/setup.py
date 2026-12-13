"""Wiring for the Researcher (worker and CLI)."""

from __future__ import annotations

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import LoadedConfig, Settings
from app.llm.client import LlmClient
from app.nlp.client import SentimentModel
from app.research.engine import Researcher


def build_llm(
    loaded: LoadedConfig, settings: Settings, sessions: async_sessionmaker[AsyncSession]
) -> LlmClient:
    return LlmClient(loaded.config.llm, sessions, settings.anthropic_api_key.get_secret_value())


def llm_mode(llm: LlmClient) -> str:
    """live / replay_only / off (no key or disabled) / key_rejected: shown on the System page."""
    if llm.auth_failed:
        return "key_rejected"
    if llm.live:
        return "live"
    return "replay_only" if llm.enabled else "off"


def build_researcher(
    loaded: LoadedConfig,
    sessions: async_sessionmaker[AsyncSession],
    sentiment: SentimentModel | None,
    llm: LlmClient | None,
    clock: Clock,
    redis: Redis | None,
    *,
    include_test: bool = False,
) -> Researcher:
    return Researcher(
        loaded.config, sessions, sentiment, llm, clock, redis,
        include_test=include_test, stream_maxlen=loaded.config.ingest.stream_maxlen,
    )  # fmt: skip
