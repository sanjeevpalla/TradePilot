"""Recover news items that fell out of an RSS feed while TradePilot was down (HLD §5.1.4, §11).

An RSS feed only holds its newest 20-50 items. When the oldest item in a fresh poll is newer than the
previous successful poll, items may have scrolled out of the window in between: a gap. The collector then
reads a second, deeper listing of the same publisher for the gap:

- ``sitemap``: the publisher's Google News sitemaps (``<news:title>``, ``<news:publication_date>``), which
  list every article of about the last 2 days. Filtered to the feed's section by URL path.
- ``google_news``: Google News search RSS (``site:publisher``), one query per day of the gap.

Items keep the publisher's publication time (``feed`` quality) but are stamped with the time TradePilot
fetched them, so a replay never sees them before they were actually recorded (HLD §5.1.6).
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import quote_plus, urlsplit

import feedparser

from app.core.clock import IST
from app.core.config import CatchupConfig, SourceConfig
from app.ingest.http_policy import FetchError, PoliteClient
from app.ingest.rss import clean_text
from app.ingest.timestamps import resolve_published
from app.ingest.types import RawItem, content_hash

log = logging.getLogger(__name__)

_NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "news": "http://www.google.com/schemas/sitemap-news/0.9",
}
GOOGLE_NEWS = "https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"

# (source, since) -> (urls, content hashes) already stored for the source since that time
KnownKeys = Callable[[str, datetime], Awaitable[tuple[set[str], set[str]]]]


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    title: str
    published: str  # ISO 8601 with offset, as the publisher wrote it


def parse_news_sitemap(content: bytes) -> list[SitemapEntry]:
    """Entries of a Google News sitemap (``urlset`` with ``news:news``). Plain sitemaps give none."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise FetchError(f"sitemap: invalid XML ({e})") from e
    out = []
    for u in root.findall("sm:url", _NS):
        loc = (u.findtext("sm:loc", default="", namespaces=_NS) or "").strip()
        news = u.find("news:news", _NS)
        if not loc or news is None:
            continue
        title = (news.findtext("news:title", default="", namespaces=_NS) or "").strip()
        published = (news.findtext("news:publication_date", default="", namespaces=_NS) or "").strip()
        if title and published:
            out.append(SitemapEntry(loc, title, published))
    return out


def _path_ok(url: str, prefixes: list[str]) -> bool:
    if not prefixes:
        return True
    path = urlsplit(url).path
    return any(path.startswith(p) for p in prefixes)


def google_news_queries(query: str, since: datetime, now: datetime) -> list[str]:
    """One search per calendar day of the gap (each returns at most 100 items), newest day first."""
    first, last = since.astimezone(IST).date(), now.astimezone(IST).date()
    days: list[date] = []
    d = last
    while d >= first:
        days.append(d)
        d -= timedelta(days=1)
    return [
        f"{query} after:{(d - timedelta(days=1)).isoformat()} before:{(d + timedelta(days=1)).isoformat()}"
        for d in days
    ]


_GN_SUFFIX = re.compile(r"\s+-\s+[^-]{2,60}$")


class FeedCatchup:
    """Deeper listing for one RSS source; called by RssCollector when its feed shows a gap."""

    def __init__(
        self,
        name: str,
        src: SourceConfig,
        cfg: CatchupConfig,
        http: PoliteClient,
        future_tolerance_s: int,
        known: KnownKeys | None,
    ):
        self.name, self.src, self.cfg, self._http = name, src, cfg, http
        self._tol = future_tolerance_s
        self._known = known

    def _item(
        self, uid: str, url: str | None, title: str, published: str, now: datetime, via: str
    ) -> RawItem:
        published_at, quality = resolve_published(
            published, fetched_at=now, tz_default=self.src.tz_default, future_tolerance_s=self._tol
        )
        return RawItem(
            source=self.name,
            source_type=self.src.source_type,
            publisher=self.src.publisher,
            source_uid=uid,
            headline=title,
            url=url,
            published_at=published_at,
            fetched_at=now,
            ts_quality=quality,
            raw={"via": via, "published": published},
        )

    async def _sitemaps(self, since: datetime, now: datetime) -> list[RawItem]:
        items: list[RawItem] = []
        for url in self.cfg.urls:  # newest first: stop once a sitemap reaches back past the gap
            res = await self._http.get(self.name, url, budget=self.src.daily_budget)
            entries = parse_news_sitemap(res.content)
            oldest: datetime | None = None
            for e in entries:
                title = clean_text(e.title)
                if not title or not _path_ok(e.url, self.cfg.path_prefixes):
                    continue
                item = self._item(e.url, e.url, title, e.published, now, "sitemap")
                oldest = item.published_at if oldest is None else min(oldest, item.published_at)
                if item.published_at >= since:
                    items.append(item)
            if entries and oldest is not None and oldest < since:
                break
        return items

    async def _google_news(self, since: datetime, now: datetime) -> list[RawItem]:
        if not self.cfg.query:
            return []
        items: list[RawItem] = []
        for q in google_news_queries(self.cfg.query, since, now):
            res = await self._http.get(
                self.name, GOOGLE_NEWS.format(q=quote_plus(q)), budget=self.src.daily_budget
            )
            for e in feedparser.parse(res.content).entries:
                title = clean_text(e.get("title"))
                uid = (e.get("id") or e.get("link") or "").strip()
                if not title or not uid:
                    continue
                title = _GN_SUFFIX.sub("", title)  # "Headline - NDTV Profit" -> "Headline"
                item = self._item(
                    f"gn:{uid}", e.get("link"), title, e.get("published") or "", now, "google_news"
                )
                if item.published_at >= since:
                    items.append(item)
        return items

    async def fetch(self, since: datetime, now: datetime, seen: list[RawItem]) -> list[RawItem]:
        """Items published since ``since`` that are not in ``seen`` (this poll) or already stored."""
        since = max(since, now - timedelta(days=self.cfg.max_days))
        if self.cfg.kind == "sitemap":
            found = await self._sitemaps(since, now)
        elif self.cfg.kind == "google_news":
            found = await self._google_news(since, now)
        else:
            return []
        urls = {i.url for i in seen if i.url} | {i.source_uid for i in seen}
        hashes = {i.content_hash for i in seen}
        if self._known is not None:
            known_urls, known_hashes = await self._known(self.name, since - timedelta(hours=6))
            urls |= known_urls
            hashes |= known_hashes
        out: dict[str, RawItem] = {}
        for i in found:
            if i.source_uid in urls or (i.url and i.url in urls) or i.content_hash in hashes:
                continue
            out.setdefault(i.source_uid, i)
            hashes.add(content_hash(i.headline))
        log.info(
            "feed catch-up",
            extra={
                "source": self.name,
                "via": self.cfg.kind,
                "since": since.isoformat(),
                "found": len(found),
                "new": len(out),
            },
        )
        return list(out.values())
