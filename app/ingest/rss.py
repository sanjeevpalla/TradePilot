"""Generic RSS/Atom collector: media news, policy (RBI, SEBI, PIB) and NSE filings RSS (HLD §5.1)."""

from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime
from typing import Any

import feedparser

from app.core.config import SourceConfig
from app.ingest.http_policy import PoliteClient
from app.ingest.timestamps import resolve_published
from app.ingest.types import RawItem

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_NSE_SUBJECT = re.compile(r"\s*\|\s*SUBJECT:\s*(.*)$", re.S)
_MAX_BODY = 20_000


def clean_text(value: str | None) -> str | None:
    if not value:
        return None
    text = _WS.sub(" ", html.unescape(_TAG.sub(" ", value))).strip()
    return text[:_MAX_BODY] or None


def _entry_raw(e: Any) -> dict[str, Any]:
    keys = ("id", "title", "link", "published", "updated", "summary", "author")
    raw = {k: dict.get(e, k) for k in keys if dict.get(e, k)}
    if tags := e.get("tags"):
        raw["tags"] = [t.get("term") for t in tags if t.get("term")]
    return raw


def _uid(e: Any) -> str | None:
    for k in ("id", "link"):
        if v := (e.get(k) or "").strip():
            return v
    title = (e.get("title") or "").strip()
    if not title:
        return None
    return "h:" + hashlib.sha256(f"{title}|{e.get('published', '')}".encode()).hexdigest()


def parse_feed(
    content: bytes,
    *,
    source: str,
    cfg: SourceConfig,
    fetched_at: datetime,
    future_tolerance_s: int,
) -> list[RawItem]:
    feed = feedparser.parse(content)
    items: list[RawItem] = []
    for e in feed.entries:
        uid = _uid(e)
        title = clean_text(e.get("title"))
        if not uid or not title:
            continue
        body = clean_text(e.get("summary"))
        if cfg.source_type == "filing" and body and (m := _NSE_SUBJECT.search(body)):
            # NSE RSS: title is the company name; description is "<text> |SUBJECT: <subject>".
            # The subject is free text, not the exchange category, so source_category stays empty
            # (the category comes from the JSON collector).
            company, text = title, body[: m.start()].strip()
            title = f"{company}: {text}" if text else company
        published_at, quality = resolve_published(
            dict.get(e, "published") or dict.get(e, "updated"),
            fetched_at=fetched_at,
            tz_default=cfg.tz_default,
            future_tolerance_s=future_tolerance_s,
        )
        items.append(
            RawItem(
                source=source,
                source_type=cfg.source_type,
                publisher=cfg.publisher,
                source_uid=uid,
                headline=title,
                body=body,
                url=e.get("link"),
                published_at=published_at,
                fetched_at=fetched_at,
                ts_quality=quality,
                raw=_entry_raw(e),
            )
        )
    return items


class RssCollector:
    def __init__(self, name: str, cfg: SourceConfig, http: PoliteClient, future_tolerance_s: int):
        self.name = name
        self.cfg = cfg
        self._http = http
        self._future_tol = future_tolerance_s

    async def poll(self, now: datetime) -> list[RawItem]:
        res = await self._http.get(self.name, self.cfg.url, budget=self.cfg.daily_budget, conditional=True)
        if res.not_modified:
            return []
        return parse_feed(
            res.content, source=self.name, cfg=self.cfg, fetched_at=now, future_tolerance_s=self._future_tol
        )
