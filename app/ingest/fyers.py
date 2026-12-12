"""Fyers API v3 REST client: auth code exchange, profile, historical candles (HLD §5.1.3, decision 15).

Fyers is the bulk history source for backfill and, in a later milestone, the backup live feed.
Read-only: no order methods.
"""

from __future__ import annotations

import csv
import hashlib
import io
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.clock import IST
from app.core.config import FyersConfig
from app.ingest.candles import Bar, ist_midnight
from app.ingest.kite import RateLimiter

FYERS_RESOLUTIONS = {"1m": "1", "5m": "5", "15m": "15", "1d": "1D"}


class FyersError(Exception):
    def __init__(self, message: str, status: int | None = None, code: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class FyersTokenError(FyersError):
    pass


def fyers_auth_url(cfg: FyersConfig, client_id: str, redirect_uri: str, state: str) -> str:
    q = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "state": state}
    return f"{cfg.api}/generate-authcode?{urlencode(q)}"


class FyersRest:
    def __init__(
        self,
        cfg: FyersConfig,
        client_id: str,
        access_token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._cfg = cfg
        self._client_id = client_id
        self._token = access_token
        self._client = httpx.AsyncClient(timeout=30, transport=transport)
        self._limit = RateLimiter(cfg.history_rps)

    async def aclose(self) -> None:
        await self._client.aclose()

    def auth_url(self, redirect_uri: str, state: str) -> str:
        return fyers_auth_url(self._cfg, self._client_id, redirect_uri, state)

    async def _call(self, method: str, url: str, **kw) -> dict[str, Any]:
        try:
            r = await self._client.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise FyersError(f"{type(e).__name__}: {e}") from e
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or body.get("s") != "ok":
            msg = body.get("message") or f"HTTP {r.status_code}"
            cls = FyersTokenError if r.status_code == 401 or "token" in msg.lower() else FyersError
            raise cls(msg, r.status_code, body.get("code"))
        return body

    def _auth(self) -> dict[str, str]:
        if not self._token:
            raise FyersTokenError("no Fyers access token; run: python -m app.ingest.login fyers")
        return {"Authorization": f"{self._client_id}:{self._token}", "version": "3"}

    async def validate_authcode(self, auth_code: str, secret_key: str) -> str:
        app_hash = hashlib.sha256(f"{self._client_id}:{secret_key}".encode()).hexdigest()
        body = await self._call(
            "POST",
            f"{self._cfg.api}/validate-authcode",
            json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
        )
        self._token = body["access_token"]
        return self._token

    async def profile(self) -> dict[str, Any]:
        return (await self._call("GET", f"{self._cfg.api}/profile", headers=self._auth())).get("data", {})

    async def history(
        self, symbol: str, fyers_symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[Bar]:
        chunk = timedelta(days=self._cfg.history_chunk_days[interval])
        out: list[Bar] = []
        a = start
        while a <= end:
            b = min(end, a + chunk - timedelta(seconds=1))
            await self._limit.wait()
            body = await self._call(
                "GET",
                f"{self._cfg.data}/history",
                headers=self._auth(),
                params={
                    "symbol": fyers_symbol,
                    "resolution": FYERS_RESOLUTIONS[interval],
                    "date_format": "0",
                    "range_from": str(int(a.timestamp())),
                    "range_to": str(int(b.timestamp())),
                    "cont_flag": "1",
                },
            )
            out += parse_fyers_candles(body.get("candles") or [], symbol, interval)
            a = b + timedelta(seconds=1)
        return out


def parse_fyers_candles(rows: list[list], symbol: str, interval: str) -> list[Bar]:
    out = []
    for r in rows:
        ts = datetime.fromtimestamp(int(r[0]), UTC)
        if interval == "1d":
            ts = ist_midnight(ts.astimezone(IST).date())
        out.append(
            Bar(
                symbol=symbol,
                interval=interval,
                ts=ts,
                o=float(r[1]),
                h=float(r[2]),
                l=float(r[3]),
                c=float(r[4]),
                volume=int(r[5]),
                oi=None,
                source="fyers",
            )
        )
    return out


def parse_symbol_master(text: str) -> dict[int, str]:
    """Fyers NSE_CM.csv -> {NSE exchange token: Fyers symbol}, EQ series only. Column 12 is the exchange
    token, which equals Kite's ``exchange_token`` for the same NSE equity; column 9 is the symbol.
    Indices are mapped in config instead (their tokens differ between the two brokers)."""
    out = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) > 12 and row[12].strip().isdigit() and row[9].strip().endswith("-EQ"):
            out[int(row[12])] = row[9].strip()
    return out
