"""News-like sources beyond RSS (HLD §5.1, §5.1.2): NSE bulk/block/short deals, Finnhub general news,
and MoSPI's advance release calendar document. Each returns RawItems for ``news_item``, like the RSS
and NSE filings collectors, and runs in the same SourceLoop.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from app.core.config import SourceConfig
from app.ingest.http_policy import FetchError, PoliteClient, nse_get
from app.ingest.types import RawItem


def _json(content: bytes, source: str) -> Any:
    try:
        return json.loads(content)
    except ValueError as e:
        raise FetchError(f"{source}: invalid JSON ({len(content)} bytes)") from e


# -- NSE bulk, block and short-selling deals ---------------------------------------------------------
_DEAL_KINDS = {
    "BULK_DEALS_DATA": "Bulk deal",
    "BLOCK_DEALS_DATA": "Block deal",
    "SHORT_DEALS_DATA": "Short selling",
}


def _qty(v: Any) -> str:
    try:
        return f"{int(float(str(v).replace(',', ''))):,}"
    except (TypeError, ValueError):
        return str(v or "?")


def parse_large_deals(
    data: dict[str, Any], *, source: str, cfg: SourceConfig, fetched_at: datetime
) -> list[RawItem]:
    """One item per deal. NSE gives only the deal date, not a time, so published_at is the time
    TradePilot first saw it (``inferred``): the deal is usable from then, never earlier."""
    items = []
    for key, category in _DEAL_KINDS.items():
        for r in data.get(key) or []:
            sym = (r.get("symbol") or "").strip().upper()
            if not sym:
                continue
            client = (r.get("clientName") or "").strip()
            side = (r.get("buySell") or "").strip().upper()
            qty, price = _qty(r.get("qty")), r.get("watp")
            name = (r.get("name") or sym).strip()
            if category == "Short selling":
                headline = f"Short selling: {qty} shares of {name} ({sym}) on {r.get('date')}"
            else:
                verb = {"BUY": "bought", "SELL": "sold"}.get(side, side.lower() or "traded")
                at = f" at Rs {price}" if price not in (None, "", "-") else ""
                headline = f"{category}: {client or 'client'} {verb} {qty} shares of {name} ({sym}){at}"
            uid = hashlib.sha1(
                "|".join(
                    str(r.get(k)) for k in ("date", "symbol", "clientName", "buySell", "qty", "watp")
                ).encode()
                + category.encode()
            ).hexdigest()
            items.append(
                RawItem(
                    source=source,
                    source_type=cfg.source_type,
                    publisher=cfg.publisher,
                    source_uid=uid,
                    headline=headline,
                    source_category=category,
                    symbol=sym,
                    published_at=fetched_at,
                    fetched_at=fetched_at,
                    ts_quality="inferred",
                    raw={**r, "deal_type": category},
                )
            )
    return items


class NseLargeDealsCollector:
    def __init__(self, name: str, cfg: SourceConfig, http: PoliteClient):
        self.name, self.cfg, self._http = name, cfg, http

    async def poll(self, now: datetime) -> list[RawItem]:
        headers = {"Referer": self.cfg.referer} if self.cfg.referer else None
        res = await nse_get(
            self._http, self.name, self.cfg.url, budget=self.cfg.daily_budget, headers=headers
        )
        data = _json(res.content, self.name)
        if not isinstance(data, dict):
            raise FetchError(f"unexpected JSON shape: {type(data).__name__}")
        return parse_large_deals(data, source=self.name, cfg=self.cfg, fetched_at=now)


# -- Finnhub general news --------------------------------------------------------------------------
def parse_finnhub_news(
    data: list[dict[str, Any]],
    *,
    source: str,
    cfg: SourceConfig,
    fetched_at: datetime,
    future_tolerance_s: int,
) -> list[RawItem]:
    items = []
    for r in data or []:
        uid, headline = str(r.get("id") or "").strip(), (r.get("headline") or "").strip()
        if not uid or not headline:
            continue
        stamp = r.get("datetime")
        published = datetime.fromtimestamp(int(stamp), tz=UTC) if stamp else fetched_at
        quality = "feed" if stamp else "inferred"
        if (published - fetched_at).total_seconds() > future_tolerance_s:
            published, quality = fetched_at, "inferred"
        items.append(
            RawItem(
                source=source,
                source_type=cfg.source_type,
                publisher=(r.get("source") or cfg.publisher),
                source_uid=uid,
                headline=headline,
                body=(r.get("summary") or "").strip() or None,
                url=r.get("url"),
                source_category=r.get("category"),
                published_at=published,
                fetched_at=fetched_at,
                ts_quality=quality,
                raw=r,
            )
        )
    return items


class FinnhubNewsCollector:
    def __init__(
        self, name: str, cfg: SourceConfig, http: PoliteClient, api_key: str, future_tolerance_s: int
    ):
        self.name, self.cfg, self._http, self._key, self._tol = name, cfg, http, api_key, future_tolerance_s
        self._min_id = 0

    async def poll(self, now: datetime) -> list[RawItem]:
        params = {"category": "general", "token": self._key}
        if self._min_id:
            params["minId"] = str(self._min_id)
        res = await self._http.get(self.name, self.cfg.url, budget=self.cfg.daily_budget, params=params)
        data = _json(res.content, self.name)
        if not isinstance(data, list):
            raise FetchError(f"unexpected JSON shape: {type(data).__name__}")
        items = parse_finnhub_news(
            data, source=self.name, cfg=self.cfg, fetched_at=now, future_tolerance_s=self._tol
        )
        ids = [int(r["id"]) for r in data if str(r.get("id", "")).isdigit()]
        if ids:
            self._min_id = max(ids)
        return items


# -- MoSPI advance release calendar ----------------------------------------------------------------
MOSPI_BASE = "https://www.mospi.gov.in/"


def parse_mospi_calendar(
    data: dict[str, Any], *, source: str, cfg: SourceConfig, fetched_at: datetime
) -> list[RawItem]:
    doc = data.get("data") or {}
    path, name = doc.get("url"), (doc.get("filename") or "").strip()
    if not path or not name:
        return []
    title = name.split("-", 1)[1] if "-" in name and name.split("-", 1)[0].isdigit() else name
    created = doc.get("created_at")
    published, quality = fetched_at, "inferred"
    if created:
        published = datetime.fromisoformat(created.replace("Z", "+00:00"))
        quality = "feed"
    return [
        RawItem(
            source=source,
            source_type=cfg.source_type,
            publisher=cfg.publisher,
            source_uid=str(doc.get("id") or path),
            headline=f"MoSPI advance release calendar updated: {title.removesuffix('.pdf')}",
            url=MOSPI_BASE + quote(path),
            source_category="Release calendar",
            published_at=published,
            fetched_at=fetched_at,
            ts_quality=quality,
            raw=doc,
        )
    ]


class MospiCalendarCollector:
    def __init__(self, name: str, cfg: SourceConfig, http: PoliteClient):
        self.name, self.cfg, self._http = name, cfg, http

    async def poll(self, now: datetime) -> list[RawItem]:
        res = await self._http.get(self.name, self.cfg.url, budget=self.cfg.daily_budget)
        return parse_mospi_calendar(
            _json(res.content, self.name), source=self.name, cfg=self.cfg, fetched_at=now
        )
