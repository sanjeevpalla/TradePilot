"""News-like sources beyond RSS (HLD §5.1, §5.1.2): NSE bulk/block/short deals, Finnhub general news,
and MoSPI's advance release calendar document. Each returns RawItems for ``news_item``, like the RSS
and NSE filings collectors, and runs in the same SourceLoop.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote

from app.core.clock import IST
from app.core.config import SourceConfig
from app.ingest.exchange_data import nse_date, num
from app.ingest.http_policy import FetchError, PoliteClient, nse_get
from app.ingest.types import RawItem

log = logging.getLogger(__name__)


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


def deal_uid(r: dict[str, Any], category: str) -> str:
    """Stable id of a deal, the same from the day's snapshot and from the history API (which
    spell dates, quantities and prices differently)."""
    day = nse_date(r.get("date"))
    qty, price = num(r.get("qty")), num(r.get("watp"))
    parts = [
        day.isoformat() if day else str(r.get("date")),
        (r.get("symbol") or "").strip().upper(),
        (r.get("clientName") or "").strip().upper(),
        (r.get("buySell") or "").strip().upper(),
        str(int(qty)) if qty is not None else "",
        f"{price:.2f}" if price is not None else "",
        category,
    ]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


# History API (``historicalOR/bulk-block-short-deals``): optionType -> (snapshot key, field prefix)
_HISTORY_TYPES = {
    "bulk_deals": "BULK_DEALS_DATA",
    "block_deals": "BLOCK_DEALS_DATA",
    "short_selling": "SHORT_DEALS_DATA",
}


def history_to_snapshot(option_type: str, rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Rows of the history API in the shape of the day's snapshot, so one parser serves both."""
    out = []
    for r in rows or []:
        if option_type == "short_selling":
            rec = {
                "date": r.get("SS_DATE"),
                "symbol": r.get("SS_SYMBOL"),
                "name": r.get("SS_NAME"),
                "qty": r.get("SS_QTY"),
            }
        else:
            rec = {
                "date": r.get("BD_DT_DATE"),
                "symbol": r.get("BD_SYMBOL"),
                "name": r.get("BD_SCRIP_NAME"),
                "clientName": r.get("BD_CLIENT_NAME"),
                "buySell": r.get("BD_BUY_SELL"),
                "qty": r.get("BD_QTY_TRD"),
                "watp": r.get("BD_TP_WATP"),
                "remarks": r.get("BD_REMARKS"),
            }
        if d := nse_date(rec.get("date")):
            rec["date"] = d.strftime("%d-%b-%Y")
        out.append(rec)
    return {_HISTORY_TYPES[option_type]: out}


def parse_large_deals(
    data: dict[str, Any],
    *,
    source: str,
    cfg: SourceConfig,
    fetched_at: datetime,
    backfilled: bool = False,
) -> list[RawItem]:
    """One item per deal. NSE gives only the deal date, not a time, so published_at is the time
    TradePilot first saw it (``inferred``): the deal is usable from then, never earlier.

    ``backfilled``: deals of past days recovered after an outage. NSE posts a day's deals in the
    evening, so published_at is 18:00 IST of the deal date (``backfill_assumed``); fetched_at stays
    the time TradePilot got them, so a replay still cannot see them earlier."""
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
            uid = deal_uid(r, category)
            published, quality = fetched_at, "inferred"
            if backfilled and (day := nse_date(r.get("date"))):
                published = min(fetched_at, datetime.combine(day, time(18, 0), tzinfo=IST))
                quality = "backfill_assumed"
            items.append(
                RawItem(
                    source=source,
                    source_type=cfg.source_type,
                    publisher=cfg.publisher,
                    source_uid=uid,
                    headline=headline,
                    source_category=category,
                    symbol=sym,
                    published_at=published,
                    fetched_at=fetched_at,
                    ts_quality=quality,
                    raw={**r, "deal_type": category},
                )
            )
    return items


class NseLargeDealsCollector:
    """The day's deals every poll. NSE's snapshot shows one day only, so on the first poll of a new
    day (or after an outage) the days since the last successful poll are re-read from the history
    API: a day's late deals and whole missed days are both recovered."""

    def __init__(self, name: str, cfg: SourceConfig, http: PoliteClient, last_ok_at: datetime | None = None):
        self.name, self.cfg, self._http = name, cfg, http
        self._last_ok_day: date | None = last_ok_at.astimezone(IST).date() if last_ok_at else None

    async def _get(self, url: str, params: dict[str, str] | None = None) -> Any:
        headers = {"Referer": self.cfg.referer} if self.cfg.referer else None
        res = await nse_get(
            self._http, self.name, url, budget=self.cfg.daily_budget, params=params, headers=headers
        )
        return _json(res.content, self.name)

    async def _history(self, start: date, end: date, now: datetime) -> list[RawItem]:
        cu = self.cfg.catchup
        if cu is None or not cu.urls:
            return []
        start = max(start, end - timedelta(days=cu.max_days))
        params = {"from": start.strftime("%d-%m-%Y"), "to": end.strftime("%d-%m-%Y")}
        items: list[RawItem] = []
        for option_type in _HISTORY_TYPES:
            data = await self._get(cu.urls[0], {"optionType": option_type, **params})
            rows = data.get("data") if isinstance(data, dict) else None
            items += parse_large_deals(
                history_to_snapshot(option_type, rows or []),
                source=self.name,
                cfg=self.cfg,
                fetched_at=now,
                backfilled=True,
            )
        log.info("deals catch-up", extra={"source": self.name, **params, "deals": len(items)})
        return items

    async def poll(self, now: datetime) -> list[RawItem]:
        data = await self._get(self.cfg.url)
        if not isinstance(data, dict):
            raise FetchError(f"unexpected JSON shape: {type(data).__name__}")
        items = parse_large_deals(data, source=self.name, cfg=self.cfg, fetched_at=now)
        today = now.astimezone(IST).date()
        if self._last_ok_day is not None and self._last_ok_day < today:
            items += await self._history(self._last_ok_day, today - timedelta(days=1), now)
        self._last_ok_day = today
        return items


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
