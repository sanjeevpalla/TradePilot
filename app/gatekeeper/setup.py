"""Build the gatekeeper from the loaded config and its side files."""

from __future__ import annotations

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import LoadedConfig
from app.db.repos import market as market_repo
from app.gatekeeper.categories import CategoryMap
from app.gatekeeper.engine import Gatekeeper
from app.gatekeeper.entities import AliasIndex, EntityLinker, MacroTagger
from app.llm.client import LlmClient
from app.nlp.client import Embedder


def build_linker(loaded: LoadedConfig) -> EntityLinker:
    g = loaded.config.gatekeeper
    return EntityLinker(
        AliasIndex(loaded.side_yaml(g.aliases_file)),
        MacroTagger(g.macro_keywords),
        g.macro_source_types,
        g.max_symbols_per_item,
    )


def build_gatekeeper(
    loaded: LoadedConfig,
    sessions: async_sessionmaker[AsyncSession],
    embedder: Embedder,
    clock: Clock,
    redis: Redis | None,
    llm: LlmClient | None = None,
) -> Gatekeeper:
    cfg = loaded.config

    async def universe(day):
        async with sessions() as s:
            return await market_repo.universe_symbols_nearest(s, day)

    return Gatekeeper(
        cfg,
        sessions,
        build_linker(loaded),
        CategoryMap(loaded.side_yaml(cfg.gatekeeper.categories_file)),
        embedder,
        clock,
        universe,
        redis=redis,
        stream_maxlen=cfg.ingest.stream_maxlen,
        llm=llm,
    )
