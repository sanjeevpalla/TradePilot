"""LLM fallback for entity linking (``link_entity``, HLD §5.1.4, §9.2).

An item the alias table could not link (method ``none``) goes to the LLM only when it comes from a source
type in ``link_entity_source_types`` and a capitalised headline word is a distinctive word of a universe
company's aliases (``CandidateIndex``). The LLM picks the one candidate the item is about, or none:

- ``llm``: linked, entity confidence "llm" (grade C: can move S, cannot make a card) until the trader
  approves it in the review queue;
- ``llm_none``: the LLM says the item is about none of them; dropped;
- ``llm_failed``: no answer (LLM off, error, timeout, or the daily cap reached); dropped and queued for
  review with its candidates, so the trader can still link it ("not scored until linked", HLD §9.2).

A decision already taken on the item (a rebuild) is kept: approved links stay confirmed, rejected stay out.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, datetime

from app.core.clock import IST
from app.core.config import GatekeeperConfig
from app.db.models import NewsItem
from app.gatekeeper.entities import AliasIndex, CandidateIndex, LinkResult
from app.llm import tasks
from app.llm.client import LlmClient

SUMMARY_CHARS = 600


class LlmLinker:
    def __init__(self, cfg: GatekeeperConfig, llm: LlmClient, aliases: AliasIndex):
        self._g = cfg
        self._llm = llm
        self._sem = asyncio.Semaphore(max(cfg.link_entity_concurrency, 1))
        self._calls: Counter[date] = Counter()
        self.set_aliases(aliases)

    def set_aliases(self, aliases: AliasIndex) -> None:
        self._aliases = aliases
        self._index = CandidateIndex(aliases)

    def wants(self, item: NewsItem, link: LinkResult) -> bool:
        return link.method == "none" and item.source_type in self._g.link_entity_source_types

    def candidates(self, item: NewsItem, universe: set[str]) -> list[str]:
        return self._index.candidates(item.headline, universe, self._g.link_entity_candidates)

    async def link(self, item: NewsItem, candidates: list[str], now: datetime) -> LinkResult:
        cand = tuple(candidates)
        day = now.astimezone(IST).date()
        if self._calls[day] >= self._g.link_entity_max_per_day:
            return LinkResult((), "llm_failed", candidates=cand)
        self._calls[day] += 1
        if len(self._calls) > 3:
            self._calls.pop(min(self._calls))
        names = {s: self._aliases.names.get(s, [s])[:4] for s in candidates}
        summary = " ".join((item.body or "").split())[:SUMMARY_CHARS]
        async with self._sem:
            res, links = await tasks.link_entity(
                self._llm, headline=item.headline, summary=summary, publisher=item.publisher or item.source,
                candidates=names, max_links=1,
            )  # fmt: skip
        if links is None:
            return LinkResult((), "llm_failed", candidates=cand)
        if not links:
            return LinkResult((), "llm_none", candidates=cand)
        return LinkResult(
            tuple(lk.symbol for lk in links), "llm", matched=tuple(lk.name for lk in links), candidates=cand
        )
