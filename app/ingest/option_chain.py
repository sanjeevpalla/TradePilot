"""NSE option chain snapshots (HLD §5.1 "Derivatives", veto V9).

NSE keeps no history of the intraday chain, so it is recorded from day one. Each run takes every
configured index (nearest ``index_expiries`` expiries) and one batch of universe stocks (nearest
expiry); with ``stock_batches: 5`` and a 3-minute interval each stock is seen every 15 minutes.
Expiries come from NSE's contract-info endpoint, cached per symbol per day.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any

from app.core.clock import IST
from app.db import models as m
from app.db.repos import datasets as repo
from app.ingest.exchange_data import inum, nse_date, num
from app.ingest.jobs import JobContext

log = logging.getLogger(__name__)


def parse_expiries(data: dict[str, Any]) -> list[date]:
    out = [d for d in (nse_date(x) for x in data.get("expiryDates") or []) if d]
    return sorted(out)


def parse_option_chain(data: dict[str, Any], symbol: str) -> list[dict[str, Any]]:
    """Rows of oi_snapshot from an option-chain-v3 response (one expiry)."""
    rec = data.get("records") or {}
    stamp = (rec.get("timestamp") or "").strip()
    if not stamp:
        return []
    ts = datetime.strptime(stamp, "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
    underlying = num(rec.get("underlyingValue"))
    rows = []
    for r in rec.get("data") or []:
        expiry = nse_date(r.get("expiryDates") or r.get("expiryDate"))
        strike = num(r.get("strikePrice"))
        if expiry is None or strike is None:
            continue
        row: dict[str, Any] = {
            "symbol": symbol,
            "expiry": expiry,
            "strike": strike,
            "ts": ts,
            "underlying_value": underlying,
        }
        for side in ("CE", "PE"):
            leg = r.get(side) or {}
            p = side.lower()
            row[f"{p}_oi"] = inum(leg.get("openInterest"))
            row[f"{p}_chg_oi"] = inum(leg.get("changeinOpenInterest"))
            row[f"{p}_volume"] = inum(leg.get("totalTradedVolume"))
            row[f"{p}_iv"] = num(leg.get("impliedVolatility"))
            row[f"{p}_ltp"] = num(leg.get("lastPrice"))
        rows.append(row)
    return rows


class OptionChainDataset:
    def __init__(self, ctx: JobContext):
        self.ctx = ctx
        self._expiries: dict[str, tuple[date, list[date]]] = {}  # symbol -> (day fetched, expiries)
        self._batch = 0

    async def _expiries_for(self, symbol: str, today: date) -> list[date]:
        cached = self._expiries.get(symbol)
        if cached and cached[0] == today:
            return cached[1]
        data = await self.ctx.get_json(self.ctx.option("contract_info_url"), params={"symbol": symbol})
        expiries = [d for d in parse_expiries(data) if d >= today]
        self._expiries[symbol] = (today, expiries)
        return expiries

    async def _chain(self, symbol: str, kind: str, expiry: date) -> list[dict[str, Any]]:
        params = {"type": kind, "symbol": symbol, "expiry": expiry.strftime("%d-%b-%Y")}
        return parse_option_chain(await self.ctx.get_json(self.ctx.cfg.url, params=params), symbol)

    async def _stock_batch(self, today: date) -> list[str]:
        stocks = self.ctx.option("stocks", "universe")
        if stocks == "universe":
            async with self.ctx.sessions() as s:
                symbols = sorted(await repo.universe_symbols(s, today))
        else:
            symbols = sorted(stocks or [])
        batches = max(1, int(self.ctx.option("stock_batches", 5)))
        batch = [s for i, s in enumerate(symbols) if i % batches == self._batch % batches]
        self._batch += 1
        return batch

    async def run(self, now: datetime) -> int:
        today = now.astimezone(IST).date()
        gap = float(self.ctx.option("request_gap_s", 1.0))
        jobs: list[tuple[str, str, int]] = [
            (sym, "Indices", int(self.ctx.option("index_expiries", 2)))
            for sym in self.ctx.option("indices", [])
        ]
        jobs += [(sym, "Equity", 1) for sym in await self._stock_batch(today)]
        rows: list[dict[str, Any]] = []
        errors = 0
        for symbol, kind, n_exp in jobs:
            try:
                for expiry in (await self._expiries_for(symbol, today))[:n_exp]:
                    rows += await self._chain(symbol, kind, expiry)
                    await asyncio.sleep(gap)
            except Exception as e:  # one symbol failing must not lose the rest of the run
                errors += 1
                log.warning(
                    "option chain failed", extra={"source": self.ctx.name, "symbol": symbol, "error": str(e)}
                )
                if errors >= 3 and not rows:
                    raise
        stamped = [{**r, "fetched_at": now} for r in rows]
        async with self.ctx.sessions.begin() as s:
            return await repo.upsert(
                s, m.OiSnapshot, stamped, ["symbol", "expiry", "strike", "ts"], overwrite=False
            )
