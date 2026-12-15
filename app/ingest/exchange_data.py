"""NSE exchange data for the vetoes and reference data (HLD §5.1, §5.1.2 #22-25).

Parsers are pure functions over the exact payloads NSE serves (fixtures in tests/fixtures); the dataset
classes fetch, parse and store. Dated archives (MWPL, bhavcopy, F&O bhavcopy, participant OI) catch up
missed trading days; the backfill command (``python -m app.ingest.datasets_backfill``) fetches years.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import zipfile
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import delete

from app.core.clock import IST
from app.db import models as m
from app.db.repos import datasets as repo
from app.db.repos import symbols as symbols_repo
from app.ingest.candles import ist_midnight
from app.ingest.jobs import JobContext, NotPublishedYet, run_dated

log = logging.getLogger(__name__)


# -- small helpers -----------------------------------------------------------------------------------
def nse_date(value: str | None) -> date | None:
    """'11-Dec-2026', '11-DEC-2026', '11-Dec-2026 08:09:02' or '2026-12-11' -> date."""
    if not value:
        return None
    v = value.strip().split(" ")[0]
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            text = v.title() if fmt == "%d-%b-%Y" else v
            return datetime.strptime(text, fmt).replace(tzinfo=IST).date()
        except ValueError:
            continue
    return None


def num(value: Any) -> float | None:
    if value is None:
        return None
    v = str(value).strip().replace(",", "")
    if v in ("", "-", "NA", "nil", "None"):
        return None
    neg = v.startswith("(") and v.endswith(")")
    try:
        f = float(v.strip("()"))
    except ValueError:
        return None
    return -f if neg else f


def inum(value: Any) -> int | None:
    f = num(value)
    return int(f) if f is not None else None


def _unzip_first(data: bytes, suffix: str = ".csv") -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(suffix))
        return z.read(name).decode("utf-8", "replace")


def _csv_rows(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text), skipinitialspace=True)
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]


# -- F&O ban list -----------------------------------------------------------------------------------
_BAN_DATE = re.compile(r"Trade Date\s+(\d{2}-[A-Za-z]{3}-\d{4})", re.I)


def parse_fo_ban(text: str) -> tuple[date, list[str]]:
    m_ = _BAN_DATE.search(text)
    if not m_:
        raise ValueError("ban list: no trade date in header")
    day = nse_date(m_.group(1))
    assert day is not None
    symbols = []
    for line in text.splitlines()[1:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit() and parts[1]:
            symbols.append(parts[1].upper())
    return day, symbols


# -- MWPL (combined OI) -----------------------------------------------------------------------------
def parse_combineoi(data: bytes) -> list[dict[str, Any]]:
    rows = []
    for r in _csv_rows(_unzip_first(data)):
        # Files before about December 2025 have no future-equivalent OI: NSE then measured the ban limit on
        # plain open interest, so that is the figure compared with the MWPL for those days.
        mwpl = inum(r.get("MWPL"))
        fut_eq = num(r.get("Future Equivalent Open Interest", r.get("Open Interest")))
        day, sym = nse_date(r.get("Date")), r.get("NSE Symbol")
        if not (day and sym and mwpl and fut_eq is not None):
            continue
        rows.append(
            {
                "date": day,
                "symbol": sym.upper(),
                "mwpl": mwpl,
                "open_interest": inum(r.get("Open Interest")) or 0,
                "fut_eq_oi": fut_eq,
                "mwpl_pct": round(fut_eq / mwpl * 100, 2),
                "limit_next_day": r.get("Limit for Next Day") or None,
            }
        )
    return rows


# -- ASM / GSM --------------------------------------------------------------------------------------
def parse_asm(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for key, prefix in (("longterm", "ASM-LT"), ("shortterm", "ASM-ST")):
        for r in (data.get(key) or {}).get("data") or []:
            day, sym = nse_date(r.get("asmTime")), (r.get("symbol") or "").strip()
            if not (day and sym):
                continue
            code = (r.get("survCode") or "").strip()
            rows.append(
                {
                    "date": day,
                    "symbol": sym.upper(),
                    "list": prefix,
                    "code": code,
                    "stage": f"{prefix} {r.get('asmSurvIndicator') or ''}".strip(),
                    "description": r.get("survDesc"),
                }
            )
    return rows


def parse_gsm(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in data or []:
        day, sym = nse_date(r.get("gsmTime")), (r.get("symbol") or "").strip()
        if not (day and sym):
            continue
        code = (r.get("survCode") or "").strip()
        rows.append(
            {
                "date": day,
                "symbol": sym.upper(),
                "list": "GSM",
                "code": code,
                "stage": code.split(" (")[0] or r.get("gsmStage"),
                "description": r.get("survDesc"),
            }
        )
    return rows


# -- event calendar ---------------------------------------------------------------------------------
def event_type(purpose: str) -> str:
    p = purpose.lower()
    if "result" in p:
        return "results"
    if "dividend" in p:
        return "dividend"
    if "fund raising" in p:
        return "fund_raising"
    if "split" in p or "bonus" in p:
        return "split_bonus"
    return "board_meeting"


def parse_event_calendar(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in data or []:
        day, sym, purpose = nse_date(r.get("date")), (r.get("symbol") or "").strip(), (r.get("purpose") or "")
        if not (day and sym and purpose.strip()):
            continue
        rows.append(
            {
                "symbol": sym.upper(),
                "event_type": event_type(purpose),
                "event_date": day,
                "purpose": purpose.strip(),
                "description": (r.get("bm_desc") or "").strip() or None,
                "source": "nse_event_calendar",
            }
        )
    return rows


# -- corporate actions ------------------------------------------------------------------------------
_RS = r"(?:Rs|Re|INR)\.?\s*"
_SPLIT = re.compile(rf"(?:split|sub-division).*?{_RS}([\d.]+).*?\bto\s*{_RS}([\d.]+)", re.I)
_BONUS = re.compile(r"bonus\s*(\d+)\s*:\s*(\d+)", re.I)
_RIGHTS = re.compile(r"rights\s*(\d+)\s*:\s*(\d+)", re.I)
_AMOUNT = re.compile(rf"{_RS}([\d.]+)\s*(?:/-)?\s*per\s*share", re.I)


def parse_action(subject: str) -> dict[str, Any]:
    """Classify an NSE corporate action subject. ``adjustment_factor``: prices before the ex-date are
    divided by it (split: old face value / new; bonus a:b: (a + b) / b)."""
    s = subject.strip()
    if mt := _SPLIT.search(s):
        old, new = float(mt.group(1)), float(mt.group(2))
        if new > 0:
            return {
                "action_type": "split",
                "ratio": f"{old:g}:{new:g}",
                "amount": None,
                "adjustment_factor": round(old / new, 6),
            }
    if mt := _BONUS.search(s):
        a, b = int(mt.group(1)), int(mt.group(2))
        if b > 0:
            return {
                "action_type": "bonus",
                "ratio": f"{a}:{b}",
                "amount": None,
                "adjustment_factor": round((a + b) / b, 6),
            }
    if mt := _RIGHTS.search(s):
        return {
            "action_type": "rights",
            "ratio": f"{mt.group(1)}:{mt.group(2)}",
            "amount": None,
            "adjustment_factor": None,
        }
    low = s.lower()
    if "dividend" in low:
        amounts = [float(x) for x in _AMOUNT.findall(s)]
        return {
            "action_type": "dividend",
            "ratio": None,
            "amount": round(sum(amounts), 4) if amounts else None,
            "adjustment_factor": None,
        }
    if "buy back" in low or "buyback" in low:
        return {"action_type": "buyback", "ratio": None, "amount": None, "adjustment_factor": None}
    return {"action_type": "other", "ratio": None, "amount": None, "adjustment_factor": None}


def parse_corp_actions(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in data or []:
        sym, subject = (r.get("symbol") or "").strip(), (r.get("subject") or "").strip()
        if not (sym and subject):
            continue
        rows.append(
            {
                "symbol": sym.upper(),
                "ex_date": nse_date(r.get("exDate")),
                "record_date": nse_date(r.get("recDate")),
                "subject": subject,
                "raw": r,
                **parse_action(subject),
            }
        )
    return rows


# -- index constituents -----------------------------------------------------------------------------
def parse_index_csv(text: str) -> list[tuple[str, str | None]]:
    return [(r["Symbol"].upper(), r.get("Industry") or None) for r in _csv_rows(text) if r.get("Symbol")]


def sectors_from_constituents(
    broad: dict[str, list[tuple[str, str | None]]],
    sector: dict[str, list[tuple[str, str | None]]],
    sector_order: list[str],
) -> dict[str, tuple[str | None, str | None]]:
    """symbol -> (industry, sector index). Industry from any file; sector index by priority order."""
    industry: dict[str, str | None] = {}
    for rows in list(broad.values()) + list(sector.values()):
        for sym, ind in rows:
            industry.setdefault(sym, ind)
    sector_index: dict[str, str] = {}
    for idx in sector_order:
        for sym, _ in sector.get(idx, []):
            sector_index.setdefault(sym, idx)
    return {sym: (ind, sector_index.get(sym)) for sym, ind in industry.items()}


# -- bhavcopy with delivery -------------------------------------------------------------------------
def parse_sec_bhavdata(text: str) -> list[dict[str, Any]]:
    rows = []
    for r in _csv_rows(text):
        day, sym, series = nse_date(r.get("DATE1")), r.get("SYMBOL"), r.get("SERIES")
        if not (day and sym and series):
            continue
        rows.append(
            {
                "date": day,
                "symbol": sym.upper(),
                "series": series.upper()[:4],
                "prev_close": num(r.get("PREV_CLOSE")),
                "open": num(r.get("OPEN_PRICE")),
                "high": num(r.get("HIGH_PRICE")),
                "low": num(r.get("LOW_PRICE")),
                "last": num(r.get("LAST_PRICE")),
                "close": num(r.get("CLOSE_PRICE")),
                "avg_price": num(r.get("AVG_PRICE")),
                "volume": inum(r.get("TTL_TRD_QNTY")),
                "turnover_lacs": num(r.get("TURNOVER_LACS")),
                "trades": inum(r.get("NO_OF_TRADES")),
                "deliv_qty": inum(r.get("DELIV_QTY")),
                "deliv_pct": num(r.get("DELIV_PER")),
            }
        )
    return rows


# -- F&O bhavcopy (UDiFF) ---------------------------------------------------------------------------
_FUT = {"STF": "FUTSTK", "IDF": "FUTIDX"}
_OPT = {"STO": "OPTSTK", "IDO": "OPTIDX"}


def parse_fo_bhavcopy(data: bytes) -> list[dict[str, Any]]:
    """Futures rows as they are; options summed per (underlying, expiry): CE/PE OI, change, volume."""
    out: list[dict[str, Any]] = []
    opt: dict[tuple, dict[str, Any]] = {}
    for r in _csv_rows(_unzip_first(data)):
        tp = r.get("FinInstrmTp", "")
        day, sym, expiry = nse_date(r.get("TradDt")), r.get("TckrSymb", "").upper(), nse_date(r.get("XpryDt"))
        if not (day and sym and expiry):
            continue
        if tp in _FUT:
            out.append(
                {
                    "date": day,
                    "symbol": sym,
                    "instrument": _FUT[tp],
                    "expiry": expiry,
                    "close": num(r.get("ClsPric")),
                    "settle": num(r.get("SttlmPric")),
                    "underlying_close": num(r.get("UndrlygPric")),
                    "oi": inum(r.get("OpnIntrst")),
                    "chg_oi": inum(r.get("ChngInOpnIntrst")),
                    "volume": inum(r.get("TtlTradgVol")),
                    "ce_oi": None,
                    "pe_oi": None,
                    "ce_chg_oi": None,
                    "pe_chg_oi": None,
                    "ce_volume": None,
                    "pe_volume": None,
                }
            )
        elif tp in _OPT:
            key = (day, sym, _OPT[tp], expiry)
            agg = opt.setdefault(
                key,
                {
                    "date": day,
                    "symbol": sym,
                    "instrument": _OPT[tp],
                    "expiry": expiry,
                    "close": None,
                    "settle": None,
                    "underlying_close": num(r.get("UndrlygPric")),
                    "oi": 0,
                    "chg_oi": 0,
                    "volume": 0,
                    "ce_oi": 0,
                    "pe_oi": 0,
                    "ce_chg_oi": 0,
                    "pe_chg_oi": 0,
                    "ce_volume": 0,
                    "pe_volume": 0,
                },
            )
            side = "ce" if r.get("OptnTp") == "CE" else "pe"
            oi, chg, vol = (
                inum(r.get("OpnIntrst")) or 0,
                inum(r.get("ChngInOpnIntrst")) or 0,
                inum(r.get("TtlTradgVol")) or 0,
            )
            agg[f"{side}_oi"] += oi
            agg[f"{side}_chg_oi"] += chg
            agg[f"{side}_volume"] += vol
            agg["oi"] += oi
            agg["chg_oi"] += chg
            agg["volume"] += vol
    return out + list(opt.values())


# -- participant-wise OI ----------------------------------------------------------------------------
_POI_SEGMENTS = {
    "future_index": ("Future Index Long", "Future Index Short"),
    "future_stock": ("Future Stock Long", "Future Stock Short"),
    "option_index_call": ("Option Index Call Long", "Option Index Call Short"),
    "option_index_put": ("Option Index Put Long", "Option Index Put Short"),
    "option_stock_call": ("Option Stock Call Long", "Option Stock Call Short"),
    "option_stock_put": ("Option Stock Put Long", "Option Stock Put Short"),
    "total": ("Total Long Contracts", "Total Short Contracts"),
}


def parse_participant_oi(text: str, day: date) -> list[dict[str, Any]]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Client Type"))
    rows = []
    for r in _csv_rows("\n".join(lines[start:])):
        who = r.get("Client Type", "").strip()
        if not who:
            continue
        for seg, (long_col, short_col) in _POI_SEGMENTS.items():
            lo, sh = inum(r.get(long_col)), inum(r.get(short_col))
            if lo is None or sh is None:
                continue
            rows.append(
                {
                    "date": day,
                    "participant": who.upper(),
                    "segment": seg,
                    "long_contracts": lo,
                    "short_contracts": sh,
                }
            )
    return rows


# -- FII / DII cash flows and GIFT Nifty ------------------------------------------------------------
def parse_fii_dii(data: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
    names = {"FII/FPI": "FII_NET_CR", "FII": "FII_NET_CR", "DII": "DII_NET_CR"}
    rows = []
    for r in data or []:
        inst, day, net = (
            names.get((r.get("category") or "").strip()),
            nse_date(r.get("date")),
            num(r.get("netValue")),
        )
        if not (inst and day and net is not None):
            continue
        rows.append(
            {
                "instrument": inst,
                "ts": ist_midnight(day),
                "value": net,
                "change_pct": None,
                "source": source,
                "meta": {"buy_cr": num(r.get("buyValue")), "sell_cr": num(r.get("sellValue"))},
            }
        )
    return rows


def parse_gift_nifty(data: dict[str, Any], source: str) -> list[dict[str, Any]]:
    g = data.get("giftnifty") or {}
    price = num(g.get("LASTPRICE"))
    stamp = (g.get("TIMESTMP") or "").strip()
    if price is None or not stamp:
        return []
    ts = datetime.strptime(stamp, "%d-%b-%Y %H:%M").replace(tzinfo=IST)
    return [
        {
            "instrument": "GIFT_NIFTY",
            "ts": ts,
            "value": price,
            "change_pct": num(g.get("PERCHANGE")),
            "source": source,
            "meta": {
                "expiry": g.get("EXPIRYDATE"),
                "contracts": g.get("CONTRACTSTRADED"),
                "day_change": num(g.get("DAYCHANGE")),
            },
        }
    ]


# -- symbol changes ---------------------------------------------------------------------------------
def parse_symbol_changes(data: bytes) -> list[dict[str, Any]]:
    """symbolchange.csv: NAME OF THE COMPANY, OLD SYMBOL, NEW SYMBOL, EFFECTIVE DATE (dd-MON-yyyy)."""
    rows: dict[tuple[str, date], dict[str, Any]] = {}
    for r in _csv_rows(data.decode("utf-8", "replace")):
        old, new = (r.get("OLD SYMBOL") or "").upper(), (r.get("NEW SYMBOL") or "").upper()
        day = nse_date(r.get("EFFECTIVE DATE"))
        if not (old and new and day) or old == new:
            continue
        rows[(old, day)] = {"old_symbol": old, "new_symbol": new, "effective": day,
                            "company": (r.get("NAME OF THE COMPANY") or "").strip() or None}  # fmt: skip
    return list(rows.values())


# == datasets ======================================================================================
class _Base:
    def __init__(self, ctx: JobContext):
        self.ctx = ctx

    async def _store(
        self, model, rows, keys, now: datetime, *, first_seen: bool = False, overwrite: bool = True
    ) -> int:
        """Stamp rows with the time TradePilot saw them and upsert.

        ``first_seen``: tables with ``first_seen_at`` keep the first sighting on updates.
        ``overwrite=False``: values are immutable once seen (macro), so a revision cannot be back-dated.
        """
        stamp = "first_seen_at" if first_seen else "fetched_at"
        stamped = [{**r, stamp: now} for r in rows]
        async with self.ctx.sessions.begin() as s:
            return await repo.upsert(
                s, model, stamped, keys, overwrite=overwrite, keep=(stamp,) if first_seen else ()
            )

    async def _apply_flags(self) -> None:
        async with self.ctx.sessions.begin() as s:
            day = await repo.latest_universe_date(s)
            if day:
                await repo.apply_universe_flags(s, day)


class FoBanDataset(_Base):
    """Today's ban list from the live file; missed trade dates from NSE's dated archive
    (``options.archive_url``), so a day the PC was off still has its list."""

    async def _replace(self, day: date, symbols: list[str], available: datetime) -> int:
        rows = [{"date": day, "symbol": s, "fetched_at": available} for s in symbols]
        async with self.ctx.sessions.begin() as s:
            # The published list is complete for its date: replace, so a stock leaving the ban is seen.
            await s.execute(delete(m.FoBan).where(m.FoBan.date == day))
            await repo.upsert(s, m.FoBan, rows, ["date", "symbol"])
        return len(rows)

    async def _catch_up(self, live_day: date, now: datetime) -> int:
        url = self.ctx.option("archive_url")
        if not url or self.ctx.cfg.catchup_days <= 0:
            return 0
        async with self.ctx.sessions() as s:
            have = set(await repo.distinct_dates(s, m.FoBan))
        total = 0
        for day in self.ctx.missing_days(now, None):
            marker = f"dataset:{self.ctx.name}:archived:{day.isoformat()}"
            if day >= live_day or day in have or await self.ctx.redis.exists(marker):
                continue
            data = await self.ctx.get_dated(url, day)
            if data is None:
                log.warning("ban archive missing", extra={"source": self.ctx.name, "day": day.isoformat()})
                continue
            got_day, symbols = parse_fo_ban(data.decode("utf-8", "replace"))
            # The list for trade date D is out the evening before; 21:00 IST is a safe "known by" time.
            available = min(now, datetime.combine(got_day - timedelta(days=1), time(21, 0), tzinfo=IST))
            total += await self._replace(got_day, symbols, available)
            await self.ctx.redis.set(marker, "1", ex=40 * 86400)  # zero-ban days leave no row
        return total

    async def run(self, now: datetime) -> int:
        day, symbols = parse_fo_ban((await self.ctx.get(self.ctx.cfg.url)).decode("utf-8", "replace"))
        n = await self._replace(day, symbols, now)
        n += await self._catch_up(day, now)
        await self._apply_flags()
        log.info(
            "fo ban list",
            extra={"source": self.ctx.name, "trade_date": day.isoformat(), "count": len(symbols)},
        )
        return n


class MwplDataset(_Base):
    async def run(self, now: datetime) -> int:
        async def one(day: date, available: datetime) -> int | None:
            data = await self.ctx.get_dated(self.ctx.cfg.url, day)
            if data is None:
                return None
            return await self._store(m.Mwpl, parse_combineoi(data), ["date", "symbol"], available)

        n = await run_dated(self.ctx, now, m.Mwpl, one)
        await self._apply_flags()
        return n


class SymbolChangeDataset(_Base):
    """NSE's symbol changes, then the renames applied to the market-history tables (``repos.symbols``)."""

    async def run(self, now: datetime) -> int:
        n = await self._store(
            m.SymbolChange,
            parse_symbol_changes(await self.ctx.get(self.ctx.cfg.url)),
            ["old_symbol", "effective"],
            now,
        )
        async with self.ctx.sessions.begin() as s:
            done = await symbols_repo.apply_symbol_changes(s)
        if done:
            log.info("symbol changes applied", extra={"renamed": done})
        return n


class SurveillanceDataset(_Base):
    async def run(self, now: datetime) -> int:
        asm = parse_asm(await self.ctx.get_json(self.ctx.cfg.url))
        gsm = parse_gsm(
            await self.ctx.get_json(
                self.ctx.option("gsm_url"), referer="https://www.nseindia.com/reports/gsm"
            )
        )
        n = await self._store(m.Surveillance, asm + gsm, ["date", "symbol", "list", "code"], now)
        await self._apply_flags()
        return n


class EventCalendarDataset(_Base):
    async def run(self, now: datetime) -> int:
        rows = parse_event_calendar(await self.ctx.get_json(self.ctx.cfg.url))
        return await self._store(
            m.CorporateEvent, rows, ["symbol", "event_date", "purpose"], now, first_seen=True
        )


class CorpActionsDataset(_Base):
    async def run(self, now: datetime) -> int:
        today = now.astimezone(IST).date()
        params = {
            "index": "equities",
            "from_date": (today - timedelta(days=int(self.ctx.option("days_back", 7)))).strftime("%d-%m-%Y"),
            "to_date": (today + timedelta(days=int(self.ctx.option("days_ahead", 60)))).strftime("%d-%m-%Y"),
        }
        rows = parse_corp_actions(await self.ctx.get_json(self.ctx.cfg.url, params=params))
        rows = [r for r in rows if r["ex_date"] is not None]
        return await self._store(
            m.CorporateAction, rows, ["symbol", "ex_date", "subject"], now, first_seen=True
        )


class IndexConstituentsDataset(_Base):
    async def run(self, now: datetime) -> int:
        today = now.astimezone(IST).date()
        broad_cfg: dict[str, str] = self.ctx.option("broad", {})
        sector_cfg: dict[str, str] = self.ctx.option("sector", {})
        broad: dict[str, list] = {}
        sector: dict[str, list] = {}
        for target, cfgmap in ((broad, broad_cfg), (sector, sector_cfg)):
            for idx, file in cfgmap.items():
                text = (await self.ctx.get(self.ctx.cfg.url.format(file=file))).decode("utf-8", "replace")
                target[idx] = parse_index_csv(text)
        rows = [
            {"date": today, "index_symbol": idx, "symbol": sym, "industry": ind}
            for group in (broad, sector)
            for idx, members in group.items()
            for sym, ind in members
        ]
        n = await self._store(m.IndexConstituent, rows, ["date", "index_symbol", "symbol"], now)
        sectors = sectors_from_constituents(broad, sector, list(sector_cfg))
        async with self.ctx.sessions.begin() as s:
            updated = await repo.set_instrument_sectors(s, sectors)
        log.info("sectors set", extra={"source": self.ctx.name, "instruments": updated})
        return n


class BhavcopyDataset(_Base):
    async def run(self, now: datetime) -> int:
        async def one(day: date, available: datetime) -> int | None:
            data = await self.ctx.get_dated(self.ctx.cfg.url, day)
            if data is None:
                return None
            rows = parse_sec_bhavdata(data.decode("utf-8", "replace"))
            return await self._store(m.EqBhavcopy, rows, ["date", "symbol", "series"], available)

        return await run_dated(self.ctx, now, m.EqBhavcopy, one)


class FoBhavcopyDataset(_Base):
    async def run(self, now: datetime) -> int:
        async def one(day: date, available: datetime) -> int | None:
            data = await self.ctx.get_dated(self.ctx.cfg.url, day)
            if data is None:
                return None
            rows = parse_fo_bhavcopy(data)
            return await self._store(
                m.FoBhavcopy, rows, ["date", "symbol", "instrument", "expiry"], available
            )

        return await run_dated(self.ctx, now, m.FoBhavcopy, one)


class ParticipantOiDataset(_Base):
    async def run(self, now: datetime) -> int:
        async def one(day: date, available: datetime) -> int | None:
            data = await self.ctx.get_dated(self.ctx.cfg.url, day)
            if data is None:
                return None
            rows = parse_participant_oi(data.decode("utf-8", "replace"), day)
            return await self._store(m.ParticipantOi, rows, ["date", "participant", "segment"], available)

        return await run_dated(self.ctx, now, m.ParticipantOi, one)


class FiiDiiDataset(_Base):
    async def run(self, now: datetime) -> int:
        rows = parse_fii_dii(await self.ctx.get_json(self.ctx.cfg.url), self.ctx.name)
        n = await self._store(m.MacroSnapshot, rows, ["instrument", "ts"], now, overwrite=False)
        local = now.astimezone(IST)
        # The day's figures come out in the evening; before that the previous trading day's are due.
        expected = local.date() if local.time() >= time(17, 30) else local.date() - timedelta(days=1)
        while not self.ctx.calendar.is_trading_day(expected):
            expected -= timedelta(days=1)
        if not any(r["ts"].astimezone(IST).date() == expected for r in rows):
            raise NotPublishedYet(f"FII/DII figures for {expected} not out yet")
        return n


class GiftNiftyDataset(_Base):
    async def run(self, now: datetime) -> int:
        rows = parse_gift_nifty(await self.ctx.get_json(self.ctx.cfg.url), self.ctx.name)
        return await self._store(m.MacroSnapshot, rows, ["instrument", "ts"], now, overwrite=False)
