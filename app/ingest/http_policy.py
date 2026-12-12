"""Polite HTTP client shared by all collectors (HLD §5.1.4 "Polite polling").

- At most ``max_concurrent_per_host`` requests at a time per host.
- Conditional requests (ETag / If-Modified-Since) when the caller asks for them.
- A daily request budget per source (IST date); exceeding it raises BudgetExceeded.
- 429 / 503 raise RateLimited with the server's Retry-After, so the runner can wait that long.
Backoff between failed polls lives in the runner, which owns the per-source schedule.
"""

from __future__ import annotations

import asyncio
import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from app.core.clock import IST, Clock
from app.core.config import HttpConfig


class FetchError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimited(FetchError):
    def __init__(self, status: int, retry_after_s: float | None) -> None:
        super().__init__(f"rate limited (HTTP {status})", status)
        self.retry_after_s = retry_after_s


class BudgetExceeded(FetchError):
    pass


@dataclass
class FetchResult:
    status: int
    content: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    not_modified: bool = False


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, (parsedate_to_datetime(value) - now).total_seconds())
    except (TypeError, ValueError):
        return None


def backoff_delay(failures: int, base_s: float, max_s: float, rng: random.Random | None = None) -> float:
    """Exponential backoff with full jitter in [0.5, 1.5) of the nominal delay."""
    if failures <= 0:
        return 0.0
    nominal = min(max_s, base_s * 2 ** (failures - 1))
    return nominal * (0.5 + (rng or random).random())


class PoliteClient:
    def __init__(self, cfg: HttpConfig, clock: Clock, transport: httpx.AsyncBaseTransport | None = None):
        self._cfg = cfg
        self._clock = clock
        self._client = httpx.AsyncClient(
            timeout=cfg.timeout_s,
            follow_redirects=True,
            headers={"User-Agent": cfg.user_agent, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"},
            transport=transport,
        )
        self._host_locks: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(cfg.max_concurrent_per_host)
        )
        self._validators: dict[str, dict[str, str]] = {}  # url -> {etag, last-modified}
        self._budget_day: date | None = None
        self._used: dict[str, int] = defaultdict(int)

    async def aclose(self) -> None:
        await self._client.aclose()

    def requests_today(self, source: str) -> int:
        return self._used[source]

    def _charge(self, source: str, budget: int) -> None:
        today = self._clock.now().astimezone(IST).date()
        if today != self._budget_day:
            self._budget_day = today
            self._used.clear()
        if self._used[source] >= budget:
            raise BudgetExceeded(f"daily request budget of {budget} used up for {source}")
        self._used[source] += 1

    async def get(
        self,
        source: str,
        url: str,
        *,
        budget: int,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        conditional: bool = False,
    ) -> FetchResult:
        return await self.request(
            "GET", source, url, budget=budget, params=params, headers=headers, conditional=conditional
        )

    async def post_form(
        self,
        source: str,
        url: str,
        *,
        budget: int,
        data: dict[str, str],
        headers: dict[str, str] | None = None,
    ) -> FetchResult:
        """A form POST (public report pages such as NSDL's archive), with the same rules as GET."""
        return await self.request("POST", source, url, budget=budget, data=data, headers=headers)

    async def request(
        self,
        method: str,
        source: str,
        url: str,
        *,
        budget: int,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        conditional: bool = False,
    ) -> FetchResult:
        self._charge(source, budget)
        req_headers = dict(headers or {})
        key = str(httpx.URL(url, params=params))
        if conditional and (v := self._validators.get(key)):
            if "etag" in v:
                req_headers["If-None-Match"] = v["etag"]
            if "last-modified" in v:
                req_headers["If-Modified-Since"] = v["last-modified"]

        host = urlsplit(url).hostname or url
        async with self._host_locks[host]:
            try:
                resp = await self._client.request(method, url, params=params, data=data, headers=req_headers)
            except httpx.HTTPError as e:
                raise FetchError(f"{type(e).__name__}: {e}") from e

        if resp.status_code == 304:
            return FetchResult(status=304, headers=dict(resp.headers), not_modified=True)
        if resp.status_code in (429, 503):
            raise RateLimited(
                resp.status_code, parse_retry_after(resp.headers.get("retry-after"), self._clock.now())
            )
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code}", resp.status_code)

        if conditional:
            v = {k: resp.headers[k] for k in ("etag", "last-modified") if k in resp.headers}
            if v:
                self._validators[key] = v
        return FetchResult(status=resp.status_code, content=resp.content, headers=dict(resp.headers))


NSE_HOME = "https://www.nseindia.com/"


async def nse_get(
    http: PoliteClient,
    source: str,
    url: str,
    *,
    budget: int,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> FetchResult:
    """GET with NSE's website session rule (HLD §5.1.4): the website APIs need a session cookie. On
    401/403 the home page is fetched once (the client keeps the cookie) and the request is retried."""
    try:
        return await http.get(source, url, budget=budget, params=params, headers=headers)
    except FetchError as e:
        if e.status not in (401, 403) or "www.nseindia.com" not in url:
            raise
    await http.get(source, NSE_HOME, budget=budget)
    return await http.get(source, url, budget=budget, params=params, headers=headers)
