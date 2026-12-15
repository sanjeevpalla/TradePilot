"""Kite Connect REST client: session, instruments, historical candles, profile (HLD §5.1.3, §12).

Read-only by construction: there is no method to place, modify or cancel orders, and a unit test
checks that none exists. The journal reads the day's fills (GET /trades), read-only.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.clock import IST
from app.core.config import KiteConfig
from app.ingest.candles import Bar, ist_midnight

KITE_INTERVALS = {"1m": "minute", "5m": "5minute", "15m": "15minute", "1d": "day"}


class KiteError(Exception):
    def __init__(self, message: str, status: int | None = None, error_type: str | None = None):
        super().__init__(message)
        self.status = status
        self.error_type = error_type


class KiteTokenError(KiteError):
    """Access token missing, expired or invalid: the trader must log in again."""


class RateLimiter:
    """At most ``rps`` calls per second (Kite historical: 3/s)."""

    def __init__(self, rps: float):
        self._gap = 1.0 / rps
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self._gap


def parse_kite_ts(value: str) -> datetime:
    # Kite sends "2026-12-11T09:15:00+0530"
    if len(value) >= 5 and value[-5] in "+-" and value[-3] != ":":
        value = value[:-2] + ":" + value[-2:]
    return datetime.fromisoformat(value)


def kite_login_url(cfg: KiteConfig, api_key: str, redirect_params: dict[str, str] | None = None) -> str:
    """Zerodha's login page. ``redirect_params`` come back on the redirect URL (used for the state)."""
    q = {"api_key": api_key, "v": "3"}
    if redirect_params:
        q["redirect_params"] = urlencode(redirect_params)
    return f"{cfg.login_url}?{urlencode(q)}"


class KiteRest:
    def __init__(
        self,
        cfg: KiteConfig,
        api_key: str,
        access_token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._cfg = cfg
        self._api_key = api_key
        self._token = access_token
        self._client = httpx.AsyncClient(
            base_url=cfg.api, timeout=30, transport=transport, headers={"X-Kite-Version": "3"}
        )
        self._hist_limit = RateLimiter(cfg.historical_rps)

    async def aclose(self) -> None:
        await self._client.aclose()

    def login_url(self, redirect_params: dict[str, str] | None = None) -> str:
        return kite_login_url(self._cfg, self._api_key, redirect_params)

    def _auth(self) -> dict[str, str]:
        if not self._token:
            raise KiteTokenError("no Kite access token; run: python -m app.ingest.login kite")
        return {"Authorization": f"token {self._api_key}:{self._token}"}

    async def _json(self, method: str, path: str, **kw) -> Any:
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise KiteError(f"{type(e).__name__}: {e}") from e
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or body.get("status") == "error":
            err = body.get("error_type")
            cls = KiteTokenError if (r.status_code == 403 or err == "TokenException") else KiteError
            raise cls(body.get("message") or f"HTTP {r.status_code}", r.status_code, err)
        return body.get("data")

    # -- session -------------------------------------------------------------------------
    async def create_session(self, request_token: str, api_secret: str) -> dict[str, Any]:
        checksum = hashlib.sha256((self._api_key + request_token + api_secret).encode()).hexdigest()
        data = await self._json(
            "POST",
            "/session/token",
            data={"api_key": self._api_key, "request_token": request_token, "checksum": checksum},
        )
        self._token = data["access_token"]
        return data

    async def profile(self) -> dict[str, Any]:
        return await self._json("GET", "/user/profile", headers=self._auth())

    # -- the day's fills: read-only, for the journal (TradePilot never places orders) ----------
    async def trades(self) -> list[dict[str, Any]]:
        return await self._json("GET", "/trades", headers=self._auth()) or []

    # -- quotes ----------------------------------------------------------------------------
    async def quote(self, keys: list[str]) -> dict[str, Any]:
        """Full quotes for ``EXCHANGE:SYMBOL`` keys (Kite allows 500 a request, one request a second)."""
        out: dict[str, Any] = {}
        for a in range(0, len(keys), 500):
            if a:
                await asyncio.sleep(1)
            params = [("i", k) for k in keys[a : a + 500]]
            out |= await self._json("GET", "/quote", params=params, headers=self._auth()) or {}
        return out

    # -- reference data ------------------------------------------------------------------
    async def instruments(self, exchange: str) -> list[dict[str, str]]:
        """Instrument dump (CSV). Public; the auth header is sent when a token is available."""
        headers = self._auth() if self._token else None
        try:
            r = await self._client.get(f"/instruments/{exchange}", headers=headers)
        except httpx.HTTPError as e:
            raise KiteError(f"{type(e).__name__}: {e}") from e
        if r.status_code >= 400:
            raise KiteError(f"instruments {exchange}: HTTP {r.status_code}", r.status_code)
        return parse_instruments_csv(r.text)

    # -- historical candles --------------------------------------------------------------
    async def historical(
        self, symbol: str, token: int, interval: str, start: datetime, end: datetime, oi: bool = False
    ) -> list[Bar]:
        """Candles in [start, end], split into requests within Kite's per-interval day limit."""
        chunk = timedelta(days=self._cfg.historical_chunk_days[interval])
        out: list[Bar] = []
        a = start
        while a <= end:
            b = min(end, a + chunk - timedelta(seconds=1))
            await self._hist_limit.wait()
            data = await self._json(
                "GET",
                f"/instruments/historical/{token}/{KITE_INTERVALS[interval]}",
                headers=self._auth(),
                params={
                    "from": a.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
                    "to": b.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
                    "continuous": 0,
                    "oi": 1 if oi else 0,
                },
            )
            out += parse_kite_candles(data.get("candles", []), symbol, interval)
            a = b + timedelta(seconds=1)
        return out


def parse_instruments_csv(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text.strip())))


def parse_kite_candles(rows: list[list], symbol: str, interval: str) -> list[Bar]:
    out = []
    for r in rows:
        ts = parse_kite_ts(r[0])
        if interval == "1d":
            ts = ist_midnight(ts.astimezone(IST).date())
        out.append(
            Bar(
                symbol=symbol,
                interval=interval,
                ts=ts.astimezone(UTC),
                o=float(r[1]),
                h=float(r[2]),
                l=float(r[3]),
                c=float(r[4]),
                volume=int(r[5]),
                oi=int(r[6]) if len(r) > 6 else None,
                source="kite",
            )
        )
    return out
