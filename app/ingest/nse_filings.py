"""NSE corporate announcements from the exchange website JSON (HLD §5.1.4, decision 11).

- Polls the latest-20 endpoint. When none of those 20 has been seen before (startup or a gap),
  it fetches the full date range since the last successful poll, so no filing is missed.
- 3 failures in a row, or HTTP 401/403/429, start a 15-minute cool-off. The NSE RSS collector
  runs in parallel all the time, so filings keep flowing; the gatekeeper removes the duplicates.
"""

from __future__ import annotations

import json
import logging
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from app.core.clock import IST
from app.core.config import ExchangeJsonConfig, SourceConfig
from app.ingest.http_policy import FetchError, PoliteClient
from app.ingest.rss import clean_text
from app.ingest.timestamps import resolve_published
from app.ingest.types import RawItem

log = logging.getLogger(__name__)

MAX_CATCHUP_DAYS = 30  # longer gaps are a backfill job (HLD §5.1.5), not a poll
_SEEN_CAP = 20_000


def parse_announcements(
    rows: list[dict[str, Any]],
    *,
    source: str,
    cfg: SourceConfig,
    fetched_at: datetime,
    future_tolerance_s: int,
) -> list[RawItem]:
    items: list[RawItem] = []
    for r in rows:
        uid = str(r.get("seq_id") or "").strip()
        if not uid:
            continue
        text = clean_text(r.get("attchmntText"))
        # NSE's own summary of the attached PDF: the figures and dates that the one-line notice leaves
        # out ("revision in transaction charges" vs "Rs 3,550 per crore of premium from 1 Jan").
        summary = clean_text(r.get("voiceSummary"))
        name = (r.get("sm_name") or r.get("symbol") or "").strip()
        category = (r.get("desc") or "").strip() or None
        headline = text or " - ".join(x for x in (name, category) if x)
        if not headline:
            continue
        exact = bool(r.get("exchdisstime"))
        published_at, quality = resolve_published(
            r.get("exchdisstime") or r.get("an_dt"),
            fetched_at=fetched_at,
            tz_default="Asia/Kolkata",
            future_tolerance_s=future_tolerance_s,
            exact=exact,
        )
        items.append(
            RawItem(
                source=source,
                source_type=cfg.source_type,
                publisher="NSE",
                source_uid=uid,
                headline=headline,
                body="\n\n".join(x for x in (text, summary) if x) or None,
                url=r.get("attchmntFile"),
                source_category=category,
                symbol=(r.get("symbol") or "").strip() or None,
                isin=(r.get("sm_isin") or "").strip() or None,
                published_at=published_at,
                fetched_at=fetched_at,
                ts_quality=quality,
                raw=r,
            )
        )
    return items


class NseAnnouncementsCollector:
    def __init__(
        self,
        name: str,
        cfg: SourceConfig,
        http: PoliteClient,
        rules: ExchangeJsonConfig,
        future_tolerance_s: int,
        last_ok_at: datetime | None = None,
    ):
        self.name = name
        self.cfg = cfg
        self._http = http
        self._rules = rules
        self._future_tol = future_tolerance_s
        self._last_ok_at = last_ok_at
        self._seen: set[str] = set()
        self._seen_order: deque[str] = deque()
        self._failures = 0
        self._cooloff_until: datetime | None = None

    # -- cool-off state (HLD §5.1.4) -------------------------------------------------------
    def resume_at(self, now: datetime) -> datetime | None:
        """If the JSON is cooling off, the time polling may resume; else None."""
        if self._cooloff_until and now < self._cooloff_until:
            return self._cooloff_until
        return None

    def _record_failure(self, now: datetime, err: FetchError) -> None:
        self._failures += 1
        blocked = err.status in self._rules.block_statuses
        if blocked or self._failures >= self._rules.fail_threshold:
            self._cooloff_until = now + timedelta(seconds=self._rules.cooloff_s)
            log.error(
                "exchange JSON cooling off; filings continue via RSS",
                extra={
                    "source": self.name,
                    "status": err.status,
                    "failures": self._failures,
                    "fallback": self.cfg.fallback,
                    "resume_at": self._cooloff_until.isoformat(),
                },
            )
            self._failures = 0

    # -- polling ---------------------------------------------------------------------------
    def _remember(self, uids: list[str]) -> None:
        for u in uids:
            if u not in self._seen:
                self._seen.add(u)
                self._seen_order.append(u)
        while len(self._seen_order) > _SEEN_CAP:
            self._seen.discard(self._seen_order.popleft())

    async def _fetch(self, params: dict[str, str] | None) -> list[dict[str, Any]]:
        headers = {"Referer": self.cfg.referer} if self.cfg.referer else None
        res = await self._http.get(
            self.name,
            self.cfg.url,
            budget=self.cfg.daily_budget,
            params={"index": "equities", **(params or {})},
            headers=headers,
        )
        try:
            data = json.loads(res.content)
        except ValueError as e:
            raise FetchError(f"invalid JSON ({len(res.content)} bytes)", res.status) from e
        if not isinstance(data, list):
            raise FetchError(f"unexpected JSON shape: {type(data).__name__}", res.status)
        return data

    async def _catch_up(self, start: datetime, now: datetime) -> list[dict[str, Any]]:
        """Every filing from ``start``'s date to today, one day per request (a busy day has 1000+)."""
        out: list[dict[str, Any]] = []
        day, last = start.astimezone(IST).date(), now.astimezone(IST).date()
        log.info(
            "filings catch-up", extra={"source": self.name, "from": day.isoformat(), "to": last.isoformat()}
        )
        while day <= last:
            d = day.strftime("%d-%m-%Y")
            out += await self._fetch({"from_date": d, "to_date": d})
            day += timedelta(days=1)
        return out

    async def poll(self, now: datetime) -> list[RawItem]:
        try:
            rows = await self._fetch(None)
            uids = [str(r.get("seq_id")) for r in rows if r.get("seq_id")]
            if uids and not any(u in self._seen for u in uids):
                start = self._last_ok_at or (now - timedelta(days=1))
                start = max(start, now - timedelta(days=MAX_CATCHUP_DAYS))
                rows = await self._catch_up(start, now) + rows
        except FetchError as e:
            self._record_failure(now, e)
            raise
        self._failures = 0
        self._cooloff_until = None
        self._last_ok_at = now
        items = parse_announcements(
            rows, source=self.name, cfg=self.cfg, fetched_at=now, future_tolerance_s=self._future_tol
        )
        new = list({i.source_uid: i for i in items if i.source_uid not in self._seen}.values())
        self._remember([i.source_uid for i in items])
        return new
