"""Client for the nlp-service. Callers depend on the ``Embedder`` protocol, so tests use a fake."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

import httpx


class EmbedderUnavailable(Exception):
    pass


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class SentimentModel(Protocol):
    """FinBERT: per text, probabilities for positive / negative / neutral."""

    async def sentiment(self, texts: Sequence[str]) -> list[dict[str, float]]: ...


class NlpClient:
    def __init__(self, base_url: str, timeout_s: float):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout_s)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            r = await self._http.post("/embed", json={"texts": list(texts)})
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise EmbedderUnavailable(str(e) or type(e).__name__) from e
        return r.json()["vectors"]

    async def sentiment(self, texts: Sequence[str]) -> list[dict[str, float]]:
        if not texts:
            return []
        try:
            r = await self._http.post("/sentiment", json={"texts": list(texts)})
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise EmbedderUnavailable(str(e) or type(e).__name__) from e
        return r.json()["probs"]

    async def aclose(self) -> None:
        await self._http.aclose()
