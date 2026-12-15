"""Quarterly results from NSE's integrated filing XBRL (HLD §5.3.1).

Since the March 2025 quarter, listed companies file their results as an "Integrated Filing (Financials)":
NSE lists each one (per stock, newest first) with an XBRL file on nsearchives. The file holds the quarter
(context ``OneD``, about three months, no dimensions) and the year to date. Values are in rupees.

A stock is checked while it is wanted: results news in the last ``lookback_h`` hours or a results board
meeting today or yesterday, and no filing for the quarter yet. Its list is read at most every ``retry_s``;
a new filing is stored with the year-ago and previous quarters (same basis) so the Researcher can compare,
and the stock's results clusters are queued for the Researcher again.

Point in time: a filing fetched within a day of being filed is available from the time it was fetched;
older ones (the comparison quarters) are marked ``ts_assumed`` and available from their filing time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import xml.etree.ElementTree as ET  # noqa: S405 (NSE files; a DOCTYPE is refused before parsing)
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST, Clock
from app.core.config import AppConfig, ResultsXbrlConfig
from app.db.repos import market as market_repo
from app.db.repos import results as repo
from app.ingest.http_policy import FetchError, PoliteClient, nse_get

log = logging.getLogger(__name__)

SOURCE = "results_xbrl"
XI = "{http://www.xbrl.org/2003/instance}"
MAX_RETRY_S = 3600
LIVE_WITHIN = timedelta(days=1)  # fetched this soon after filing: available from the fetch

# Our key -> XBRL concepts, first found wins (Ind-AS and banking formats share the namespace).
CONCEPTS: dict[str, tuple[str, ...]] = {
    "revenue": ("RevenueFromOperations",),
    "other_income": ("OtherIncome",),
    "total_income": ("Income",),
    "finance_costs": ("FinanceCosts",),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense",),
    "pbt_before_exceptional": ("ProfitBeforeExceptionalItemsAndTax",),
    "exceptional": ("ExceptionalItemsBeforeTax", "ExceptionalItems"),
    "pbt": ("ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax"),
    "profit_owners": (
        "ProfitOrLossAttributableToOwnersOfParent",
        "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates",
    ),
    "profit": ("ProfitLossForPeriod", "ProfitLossForThePeriod"),
    "eps_diluted": (
        "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
        "DilutedEarningsLossPerShareFromContinuingOperations",
        "DilutedEarningsPerShareAfterExtraordinaryItems",
        "DilutedEarningsPerShareBeforeExtraordinaryItems",
    ),
    "interest_earned": ("InterestEarned",),
    "interest_expended": ("InterestExpended",),
    "ppop": ("OperatingProfitBeforeProvisionAndContingencies",),
    "provisions": ("ProvisionsOtherThanTaxAndContingencies",),
    "paid_up": ("PaidUpValueOfEquityShareCapital",),
    "face_value": ("FaceValueOfEquityShareCapital",),
}


class XbrlError(Exception):
    pass


@dataclass(frozen=True)
class Filing:
    """One row of NSE's integrated filing list."""

    symbol: str
    period_end: date
    basis: str  # consolidated / standalone
    filed_at: datetime
    audited: bool
    revision: bool
    xbrl: str
    seq_id: str | None


@dataclass(frozen=True)
class Parsed:
    start: date
    end: date
    format: str  # ind-as / bank
    values: dict[str, float]


def _dt(text: str | None, fmt: str) -> datetime | None:
    try:
        return datetime.strptime((text or "").strip(), fmt).replace(tzinfo=IST)
    except ValueError:
        return None


def parse_listing(payload: Any) -> list[Filing]:
    rows = payload.get("data", []) if isinstance(payload, dict) else payload or []
    out = []
    for x in rows:
        url = (x.get("xbrl") or "").strip()
        end = _dt(x.get("qe_Date"), "%d-%b-%Y")
        when = next(
            (d for k in ("broadcast_Date", "revised_Date", "creation_Date")
             if (d := _dt(x.get(k), "%d-%b-%Y %H:%M:%S")) is not None),
            None,
        )  # fmt: skip
        if not url.lower().endswith(".xml") or end is None or when is None or not x.get("symbol"):
            continue
        basis = (
            "standalone"
            if (x.get("consolidated") or "").lower().startswith(("stand", "non"))
            else "consolidated"
        )
        out.append(
            Filing(
                symbol=str(x["symbol"]).strip().upper(),
                period_end=end.date(),
                basis=basis,
                filed_at=when,
                audited=(x.get("audited") or "").strip().lower() == "audited",
                revision=(x.get("type_Sub") or "").strip().lower().startswith("revis"),
                xbrl=url,
                seq_id=str(x["seq_Id"]) if x.get("seq_Id") is not None else None,
            )
        )
    return out


def parse_xbrl(data: bytes, max_bytes: int = 30_000_000) -> Parsed:
    """The quarter in an NSE results XBRL file: its period, format and values (rupees)."""
    if len(data) > max_bytes:
        raise XbrlError(f"file of {len(data)} bytes is over the {max_bytes} limit")
    if b"<!DOCTYPE" in data[:4096].upper():
        raise XbrlError("a DOCTYPE in an XBRL file is refused")
    try:
        root = ET.fromstring(data)  # noqa: S314
    except ET.ParseError as e:
        raise XbrlError(f"not valid XML: {e}") from e
    periods: dict[str, tuple[date, date]] = {}
    for c in root.iter(XI + "context"):
        p = c.find(XI + "period")
        if c.find(XI + "scenario") is not None or p is None:
            continue
        s, e = p.find(XI + "startDate"), p.find(XI + "endDate")
        if s is None or e is None or not s.text or not e.text:
            continue
        periods[c.get("id", "")] = (date.fromisoformat(s.text.strip()), date.fromisoformat(e.text.strip()))
    quarter = sorted(
        (cid for cid, (s, e) in periods.items() if 80 <= (e - s).days <= 100), key=lambda c: (c != "OneD", c)
    )
    if not quarter:
        raise XbrlError("no three-month period in the file")
    qid = quarter[0]
    facts: dict[str, float] = {}
    for el in root:
        if el.get("contextRef") != qid or el.get("unitRef") is None:
            continue
        try:
            facts.setdefault(el.tag.rsplit("}", 1)[-1], float((el.text or "").strip()))
        except ValueError:
            continue
    values = {}
    for k, tags in CONCEPTS.items():
        hit = next((t for t in tags if t in facts), None)
        if hit is not None:
            values[k] = facts[hit]
    fmt = "bank" if "interest_earned" in values and "revenue" not in values else "ind-as"
    if not values:
        raise XbrlError("no results values in the file")
    start, end = periods[qid]
    return Parsed(start, end, fmt, values)


def _near(d: date, target: date, days: int = 10) -> bool:
    return abs((d - target).days) <= days


def comparisons(filings: list[Filing], f: Filing) -> list[Filing]:
    """The year-ago and previous quarter of ``f`` in the same basis, the latest filing of each."""
    out = []
    for target in (f.period_end - timedelta(days=365), f.period_end - timedelta(days=91)):
        same = [x for x in filings if x.basis == f.basis and _near(x.period_end, target)]
        if same:
            out.append(max(same, key=lambda x: x.filed_at))
    return out


async def fetch_list(http: PoliteClient, rc: ResultsXbrlConfig, symbol: str) -> list[Filing]:
    params = {"index": "equities", "symbol": symbol, "period_ended": "all", "type": rc.filing_type}
    res = await nse_get(http, SOURCE, rc.url, params=params, budget=rc.budget)
    return [f for f in parse_listing(json.loads(res.content or b"{}")) if f.symbol == symbol]


def row(f: Filing, p: Parsed, now: datetime) -> dict[str, Any]:
    live = now - f.filed_at <= LIVE_WITHIN
    return {
        "xbrl_url": f.xbrl, "symbol": f.symbol, "period_start": p.start, "period_end": p.end,
        "basis": f.basis, "format": p.format, "audited": f.audited, "revision": f.revision,
        "values": p.values, "seq_id": f.seq_id, "filed_at": f.filed_at, "fetched_at": now,
        "available_at": max(now, f.filed_at) if live else f.filed_at, "ts_assumed": not live,
    }  # fmt: skip


async def check_symbol(
    sessions: async_sessionmaker[AsyncSession],
    http: PoliteClient,
    rc: ResultsXbrlConfig,
    clock: Clock,
    symbol: str,
    anchor: datetime,
) -> int:
    """Store the stock's filings for this quarter (and their comparison quarters); returns the new ones."""
    listed = await fetch_list(http, rc, symbol)
    current = [f for f in listed if f.filed_at >= anchor - LIVE_WITHIN]
    wanted = {f.xbrl: f for f in current}
    for f in current:
        wanted |= {c.xbrl: c for c in comparisons(listed, f)}
    async with sessions() as s:
        known = await repo.known_urls(s, list(wanted))
    new = 0
    for url, f in wanted.items():
        if url in known:
            continue
        try:
            res = await http.get(SOURCE, url, budget=rc.budget)
            parsed = parse_xbrl(res.content or b"", rc.max_bytes)
        except (FetchError, XbrlError) as e:
            log.warning(
                "results XBRL unreadable", extra={"symbol": symbol, "url": url, "error": str(e)[:200]}
            )
            continue
        async with sessions.begin() as s:
            if await repo.save_result(s, row(f, parsed, clock.now())) and f in current:
                new += 1
    if new:
        async with sessions.begin() as s:
            n = await repo.requeue_results(s, symbol, anchor - timedelta(days=1))
        log.info("results XBRL stored", extra={"symbol": symbol, "filings": new, "clusters_requeued": n})
    return new


async def run_results_xbrl(
    sessions: async_sessionmaker[AsyncSession],
    http: PoliteClient,
    cfg: AppConfig,
    clock: Clock,
    stop: asyncio.Event,
) -> None:
    rc = cfg.results_xbrl
    if not rc.enabled:
        return
    tried: dict[str, tuple[datetime, int]] = {}  # last look, looks in a row that found nothing
    log.info("results XBRL started")
    while not stop.is_set():
        now = clock.now()
        try:
            today = now.astimezone(IST).date()
            async with sessions() as s:
                universe = {u.symbol for u in await market_repo.universe_as_of(s, today)}
                want = await repo.results_wanted(s, now, now - timedelta(hours=rc.lookback_h), today)
            for symbol, anchor in sorted(want.items(), key=lambda x: x[1]):
                if symbol not in universe or stop.is_set():
                    continue
                last, empty = tried.get(symbol, (None, 0))
                # nothing new yet: wait twice as long each time, up to an hour (a clarification about old
                # results is "results" news too, and no new filing will come for it)
                if last is not None and (now - last).total_seconds() < min(
                    rc.retry_s * 2**empty, MAX_RETRY_S
                ):
                    continue
                tried[symbol] = (now, empty + 1)
                try:
                    if await check_symbol(sessions, http, rc, clock, symbol, anchor):
                        tried.pop(symbol, None)
                except FetchError as e:
                    log.warning("results list failed", extra={"symbol": symbol, "error": str(e)[:200]})
        except Exception:
            log.exception("results XBRL pass failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=rc.poll_s)


__all__ = [
    "CONCEPTS", "Filing", "Parsed", "XbrlError", "check_symbol", "comparisons", "parse_listing", "parse_xbrl",
    "run_results_xbrl",
]  # fmt: skip
