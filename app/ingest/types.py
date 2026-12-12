from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

TsQuality = Literal["exchange_exact", "feed", "inferred", "backfill_assumed"]

_WS = re.compile(r"\s+")
_NON_WORD = re.compile(r"[^\w\s]")


def normalize_headline(text: str) -> str:
    return _WS.sub(" ", _NON_WORD.sub(" ", text.casefold())).strip()


def content_hash(headline: str) -> str:
    return hashlib.sha256(normalize_headline(headline).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RawItem:
    """A normalized item as the collector saw it (HLD §5.1.4). Timestamps are UTC-aware."""

    source: str
    source_type: str
    source_uid: str
    headline: str
    published_at: datetime
    fetched_at: datetime
    ts_quality: TsQuality
    publisher: str | None = None
    body: str | None = None
    url: str | None = None
    source_category: str | None = None
    symbol: str | None = None
    isin: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        return content_hash(self.headline)
