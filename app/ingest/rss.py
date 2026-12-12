"""Generic RSS/Atom collector: media news, policy (RBI, SEBI, PIB) and NSE filings RSS (HLD §5.1)."""

from __future__ import annotations

import hashlib
import html
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Protocol

import feedparser

from app.core.config import SourceConfig
from app.ingest.http_policy import FetchError, PoliteClient
from app.ingest.timestamps import resolve_published
from app.ingest.types import RawItem

log = logging.getLogger(__name__)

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


class Catchup(Protocol):
    async def fetch(self, since: datetime, now: datetime, seen: list[RawItem]) -> list[RawItem]: ...


# The feed "reaches back" to the previous poll when its oldest item is at most this much newer.
_OVERLAP = timedelta(minutes=5)
# A pause this long always counts as a possible gap: a feed may hold an old, re-dated item that
# makes it look as if it reached back.
_PAUSE = timedelta(minutes=30)


class RssCollector:
    """Polls one feed. With a ``catchup`` (sitemap / Google News), a gap since the last successful
    poll (power cut, network, restart) is filled from the publisher's deeper listing."""

    def __init__(
        self,
        name: str,
        cfg: SourceConfig,
        http: PoliteClient,
        future_tolerance_s: int,
        *,
        catchup: Catchup | None = None,
        last_ok_at: datetime | None = None,
    ):
        self.name = name
        self.cfg = cfg
        self._http = http
        self._future_tol = future_tolerance_s
        self._catchup = catchup
        self._last_ok_at = last_ok_at

    def has_gap(self, items: list[RawItem], now: datetime) -> bool:
        """True when items may have scrolled out of the feed since the last successful poll."""
        if self._last_ok_at is None:
            return False  # first run ever: nothing to catch up
        if not items or now - self._last_ok_at > _PAUSE:
            return True
        oldest = min(i.published_at for i in items)
        return oldest > self._last_ok_at + _OVERLAP

    async def poll(self, now: datetime) -> list[RawItem]:
        res = await self._http.get(self.name, self.cfg.url, budget=self.cfg.daily_budget, conditional=True)
        items: list[RawItem] = []
        if not res.not_modified:
            items = parse_feed(
                res.content,
                source=self.name,
                cfg=self.cfg,
                fetched_at=now,
                future_tolerance_s=self._future_tol,
            )
            if self._catchup is not None and self.has_gap(items, now):
                assert self._last_ok_at is not None
                try:
                    items += await self._catchup.fetch(self._last_ok_at - _OVERLAP, now, items)
                except FetchError as e:
                    # Keep the gap open: the next poll tries again from the same point.
                    log.warning("feed catch-up failed", extra={"source": self.name, "error": str(e)})
                    return items
        self._last_ok_at = now
        return items
