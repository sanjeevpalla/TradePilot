"""Macro and flow data (HLD §5.1 "Macro", §5.1.2): global futures, FX, yields, crude stocks, FPI flows,
GDELT geopolitical tone. Everything lands in ``macro_snapshot`` (instrument, ts, value, change_pct).

Values are immutable once stored: a later revision does not overwrite the first value seen, so a replay
never sees a number before TradePilot could have (HLD §5.1.6).
"""

from __future__ import annotations

import asyncio
import html
import io
import logging
import re
import zipfile
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from app.core.clock import IST
from app.db import models as m
from app.db.repos import datasets as repo
from app.ingest.candles import ist_midnight
from app.ingest.exchange_data import nse_date, num
from app.ingest.jobs import JobContext

log = logging.getLogger(__name__)


def _row(instrument: str, ts: datetime, value: float, change_pct: float | None, source: str, meta=None):
    return {
        "instrument": instrument,
        "ts": ts,
        "value": value,
        "change_pct": None if change_pct is None else round(change_pct, 4),
        "source": source,
        "meta": meta,
    }


class _MacroBase:
    def __init__(self, ctx: JobContext):
        self.ctx = ctx

    async def _store(self, rows: list[dict[str, Any]], now: datetime, lag: timedelta | None = None) -> int:
        """``lag``: for history, a row counts as available at ts + lag (never later than now)."""
        stamped = [{**r, "fetched_at": min(now, r["ts"] + lag) if lag else now} for r in rows]
        async with self.ctx.sessions.begin() as s:
            return await repo.upsert(s, m.MacroSnapshot, stamped, ["instrument", "ts"], overwrite=False)


# -- Yahoo Finance chart API (unofficial; HLD #37 notes the risk) ------------------------------------
def parse_yahoo_chart(data: dict[str, Any], instrument: str, source: str) -> list[dict[str, Any]]:
    res = ((data.get("chart") or {}).get("result") or [None])[0]
    if not res:
        return []
    meta = res.get("meta") or {}
    price, stamp = num(meta.get("regularMarketPrice")), meta.get("regularMarketTime")
    if price is None or not stamp:
        return []
    prev = num(meta.get("previousClose")) or num(meta.get("chartPreviousClose"))
    change = (price / prev - 1) * 100 if prev else None
    ts = datetime.fromtimestamp(int(stamp), tz=UTC)
    extra = {"symbol": meta.get("symbol"), "prev_close": prev, "currency": meta.get("currency")}
    return [_row(instrument, ts, price, change, source, extra)]


def parse_yahoo_bars(
    data: dict[str, Any], instrument: str, source: str, now: datetime, bar_s: int = 300
) -> list[dict[str, Any]]:
    """Completed bars of a chart response (close per bar). change_pct is against the previous
    session's last close, so a recovered bar means the same as a live quote."""
    res = ((data.get("chart") or {}).get("result") or [None])[0]
    if not res:
        return []
    meta = res.get("meta") or {}
    stamps = res.get("timestamp") or []
    closes = (((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    offset = timedelta(seconds=int(meta.get("gmtoffset") or 0))  # exchange-local session dates
    prev_close = num(meta.get("chartPreviousClose"))
    day_ref: dict[date, float | None] = {}
    last_close, last_day = prev_close, None
    rows = []
    for stamp, close in zip(stamps, closes, strict=False):
        if close is None:
            continue
        ts = datetime.fromtimestamp(int(stamp), tz=UTC)
        day = (ts + offset).date()
        if day != last_day:
            day_ref[day] = last_close
            last_day = day
        last_close = float(close)
        if ts + timedelta(seconds=bar_s) > now:
            continue  # the bar is still open
        ref = day_ref.get(day)
        change = (close / ref - 1) * 100 if ref else None
        rows.append(
            _row(instrument, ts, float(close), change, source, {"symbol": meta.get("symbol"), "bar": "5m"})
        )
    return rows


def yahoo_range(last: datetime | None, now: datetime) -> str:
    """The shortest chart range that reaches back to the last stored value (5-minute bars: 60 days)."""
    if last is None or now - last <= timedelta(hours=20):
        return "1d"
    if now - last <= timedelta(days=5):
        return "5d"
    return "1mo"


class YahooQuotesDataset(_MacroBase):
    """Latest quote every run, plus the 5-minute bars since the last stored value, so a gap
    (network, power) is filled from Yahoo's intraday history on the next run."""

    async def run(self, now: datetime) -> int:
        quotes: list[dict[str, Any]] = []
        bars: list[dict[str, Any]] = []
        failures = []
        for instrument, symbol in (self.ctx.option("symbols") or {}).items():
            try:
                async with self.ctx.sessions() as s:
                    last = await repo.macro_last_ts(s, instrument)
                params = {"range": yahoo_range(last, now), "interval": "5m"}
                data = await self.ctx.get_json(self.ctx.cfg.url.format(symbol=symbol), params=params)
                quotes += parse_yahoo_chart(data, instrument, self.ctx.name)
                got = parse_yahoo_bars(data, instrument, self.ctx.name, now)
                if last is not None:
                    got = [b for b in got if b["ts"] >= last - timedelta(minutes=15)]
                bars += got
            except Exception as e:
                failures.append(f"{symbol}: {e}")
            await asyncio.sleep(float(self.ctx.option("request_gap_s", 0.5)))
        if failures and not quotes:
            raise RuntimeError("; ".join(failures[:3]))
        if failures:
            log.warning("some quotes failed", extra={"source": self.ctx.name, "failed": failures})
        # A bar counts as known a while after it closes: Yahoo's futures data can be delayed.
        lag = timedelta(seconds=int(self.ctx.option("bar_available_lag_s", 900)))
        return await self._store(quotes, now) + await self._store(bars, now, lag)


# -- FRED (official API, free key) -------------------------------------------------------------------
# The keyless fredgraph.csv download sits behind Akamai, which started refusing this network in Dec 2026;
# api.stlouisfed.org is the documented route for programs.
def parse_fred_json(data: dict[str, Any], instrument: str, source: str) -> list[dict[str, Any]]:
    rows = []
    prev: float | None = None
    for o in sorted(data.get("observations") or [], key=lambda o: o.get("date") or ""):
        raw = o.get("value")
        value = num(raw) if raw not in (None, ".") else None  # "." = no value (US holiday)
        if value is None or not o.get("date"):
            continue
        day = date.fromisoformat(o["date"])
        change = (value / prev - 1) * 100 if prev else None
        rows.append(
            _row(instrument, datetime(day.year, day.month, day.day, tzinfo=UTC), value, change, source)
        )
        prev = value
    return rows


class FredDataset(_MacroBase):
    async def run(self, now: datetime) -> int:
        key = self.ctx.secret("fred_api_key")
        total = 0
        for instrument, series in (self.ctx.option("series") or {}).items():
            async with self.ctx.sessions() as s:
                last = await repo.macro_last_ts(s, instrument)
            start = (
                (last.date() - timedelta(days=30)).isoformat()
                if last
                else self.ctx.option("backfill_start", "2015-01-01")
            )
            params = {"series_id": series, "api_key": key, "file_type": "json", "observation_start": start}
            data = await self.ctx.get_json(self.ctx.cfg.url, params=params)
            # FRED posts a day's value the next US business day: history counts from obs date + 1 day.
            total += await self._store(
                parse_fred_json(data, instrument, self.ctx.name), now, timedelta(days=1)
            )
        return total


# -- US EIA weekly petroleum stocks (free API key) ---------------------------------------------------
def parse_eia(data: dict[str, Any], instrument: str, source: str) -> list[dict[str, Any]]:
    points = sorted(
        (
            (p.get("period"), num(p.get("value")), p.get("units"))
            for p in (data.get("response") or {}).get("data") or []
        ),
        key=lambda x: x[0] or "",
    )
    rows = []
    prev: float | None = None
    for period, value, units in points:
        if not period or value is None:
            continue
        day = date.fromisoformat(period)
        change = (value / prev - 1) * 100 if prev else None
        rows.append(
            _row(
                instrument,
                datetime(day.year, day.month, day.day, tzinfo=UTC),
                value,
                change,
                source,
                {"units": units},
            )
        )
        prev = value
    return rows


class EiaDataset(_MacroBase):
    async def run(self, now: datetime) -> int:
        key = self.ctx.secret("eia_api_key")
        total = 0
        for instrument, series in (self.ctx.option("series") or {}).items():
            params = {
                "api_key": key,
                "frequency": "weekly",
                "data[0]": "value",
                "facets[series][]": series,
                "sort[0][column]": "period",
                "sort[0][direction]": "desc",
                "length": "12",
            }
            # api.eia.gov's firewall refuses our browser-style User-Agent (Dec 2026) but accepts one that
            # names the HTTP library, which is what this request really is.
            headers = {"User-Agent": f"TradePilot/0.1 python-httpx/{httpx.__version__}"}
            data = await self.ctx.get_json(self.ctx.cfg.url, params=params, headers=headers)
            # The week ending Friday (period) is released the following Wednesday.
            total += await self._store(parse_eia(data, instrument, self.ctx.name), now, timedelta(days=6))
        return total


# -- NSDL FPI daily flows (HTML report) ---------------------------------------------------------------
_TAG = re.compile(r"<[^>]+>")
_SCRIPT = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
_HEADING = re.compile(r"Daily Trends in FPI Investments\s+on\s+(\d{2}-[A-Za-z]{3}-\d{4})")
_SEGMENTS = {
    "Equity": "FPI_EQUITY_NET_CR",
    "Debt-General Limit": "FPI_DEBT_GENERAL_NET_CR",
    "Debt-VRR": "FPI_DEBT_VRR_NET_CR",
    "Debt-FAR": "FPI_DEBT_FAR_NET_CR",
    "Hybrid": "FPI_HYBRID_NET_CR",
}


def _tokens(page: str) -> list[str]:
    text = _TAG.sub("\n", _SCRIPT.sub(" ", page))
    return [t for t in (html.unescape(x).strip() for x in text.split("\n")) if t]


def parse_nsdl_fpi(page: str, source: str) -> list[dict[str, Any]]:
    """Net investment (Rs crore) per segment from the 'Daily Trends in FPI Investments' table."""
    all_toks = _tokens(page)
    start = next((i for i, t in enumerate(all_toks) if _HEADING.search(t)), None)
    if start is None:
        return []
    m_ = _HEADING.search(all_toks[start])
    day = nse_date(m_.group(1)) if m_ else None
    if day is None:
        return []
    toks = all_toks[start:]
    ts = ist_midnight(day)
    rows = []
    stop = toks.index("Note") if "Note" in toks else len(toks)
    for label, instrument in _SEGMENTS.items():
        if label not in toks[:stop]:
            continue
        i = toks.index(label, 0, stop)
        j = toks.index("Sub-total", i, stop)
        gross_buy, gross_sell, net, net_usd = (num(x) for x in toks[j + 1 : j + 5])
        if net is not None:
            rows.append(
                _row(
                    instrument,
                    ts,
                    net,
                    None,
                    source,
                    {"gross_buy_cr": gross_buy, "gross_sell_cr": gross_sell, "net_usd_mn": net_usd},
                )
            )
    if "Total" in toks[:stop]:
        k = max(i for i, t in enumerate(toks[:stop]) if t == "Total")
        gross_buy, gross_sell, net, net_usd = (num(x) for x in toks[k + 1 : k + 5])
        if net is not None:
            rows.append(
                _row(
                    "FPI_TOTAL_NET_CR",
                    ts,
                    net,
                    None,
                    source,
                    {"gross_buy_cr": gross_buy, "gross_sell_cr": gross_sell, "net_usd_mn": net_usd},
                )
            )
    return rows


_DAY = re.compile(r"\d{2}-[A-Za-z]{3}-\d{4}")


def _net_after(toks: list[str], i: int) -> tuple[float | None, ...]:
    return tuple(num(x) for x in toks[i + 1 : i + 5])


def parse_nsdl_fpi_archive(page: str, source: str) -> list[dict[str, Any]]:
    """The archive report ("Daily Trends in FPI Investments up to DD-Mon-YYYY"): one block per
    reporting date of the month, each with the same segments and a day Total as the latest report."""
    toks = _tokens(page)
    start = next((i for i, t in enumerate(toks) if "Daily Trends in FPI Investments up to" in t), None)
    if start is None:
        return []
    stop = toks.index("Note", start) if "Note" in toks[start:] else len(toks)
    marks = [i for i in range(start, stop) if _DAY.fullmatch(toks[i])]
    rows = []
    for n, i in enumerate(marks):
        day = nse_date(toks[i])
        block = toks[i : marks[n + 1] if n + 1 < len(marks) else stop]
        if day is None:
            continue
        ts = ist_midnight(day)
        pos = 0
        for label, instrument in _SEGMENTS.items():
            if label not in block:
                continue
            j = block.index("Sub-total", block.index(label))
            gross_buy, gross_sell, net, net_usd = _net_after(block, j)
            pos = max(pos, j)
            if net is not None:
                meta = {"gross_buy_cr": gross_buy, "gross_sell_cr": gross_sell, "net_usd_mn": net_usd}
                rows.append(_row(instrument, ts, net, None, source, meta))
        if "Total" in block[pos:]:
            k = block.index("Total", pos)  # the day's total; a month total may follow the last day
            gross_buy, gross_sell, net, net_usd = _net_after(block, k)
            if net is not None:
                meta = {"gross_buy_cr": gross_buy, "gross_sell_cr": gross_sell, "net_usd_mn": net_usd}
                rows.append(_row("FPI_TOTAL_NET_CR", ts, net, None, source, meta))
    return rows


_HIDDEN = re.compile(r'<input type="hidden" name="(__[A-Z]+)" id="__[A-Z]+" value="([^"]*)"')


class NsdlFpiDataset(_MacroBase):
    """Latest report every run. When reporting dates were missed (PC off), the month archive
    (``options.archive_url``, an ASP.NET form) is read for each month of the gap."""

    async def _archive_month(self, upto: date) -> list[dict[str, Any]]:
        url = self.ctx.option("archive_url")
        page = (await self.ctx.get(url)).decode("utf-8", "replace")
        form = dict(_HIDDEN.findall(page))
        stamp = upto.strftime("%d-%b-%Y")
        form.update(
            {"__EVENTTARGET": "btnSubmit1", "__EVENTARGUMENT": "", "hdnDate": stamp, "txtDate": stamp}
        )
        res = await self.ctx.http.post_form(
            self.ctx.name, url, budget=self.ctx.cfg.daily_budget, data=form, headers={"Referer": url}
        )
        return parse_nsdl_fpi_archive(res.content.decode("utf-8", "replace"), self.ctx.name)

    async def _catch_up(self, last: date, latest: date, now: datetime) -> int:
        earliest = now.astimezone(IST).date() - timedelta(days=max(self.ctx.cfg.catchup_days, 0))
        start = max(last + timedelta(days=1), earliest)
        if start >= latest or not self.ctx.option("archive_url"):
            return 0
        rows: list[dict[str, Any]] = []
        month_end = start
        while month_end < latest:
            nxt = (month_end.replace(day=1) + timedelta(days=32)).replace(day=1)
            upto = min(nxt - timedelta(days=1), latest - timedelta(days=1))
            rows += [
                r for r in await self._archive_month(upto) if start <= r["ts"].astimezone(IST).date() < latest
            ]
            month_end = nxt
        # NSDL posts a reporting date's figures the next morning.
        n = await self._store(rows, now, timedelta(hours=33))
        log.info(
            "fpi archive catch-up", extra={"source": self.ctx.name, "from": start.isoformat(), "rows": n}
        )
        return n

    async def run(self, now: datetime) -> int:
        async with self.ctx.sessions() as s:
            last = await repo.macro_last_ts(s, "FPI_TOTAL_NET_CR")
        page = (await self.ctx.get(self.ctx.cfg.url)).decode("utf-8", "replace")
        rows = parse_nsdl_fpi(page, self.ctx.name)
        if not rows:
            raise ValueError("NSDL FPI report: table not found (page layout changed?)")
        n = await self._store(rows, now)
        if last is not None:
            latest = rows[0]["ts"].astimezone(IST).date()
            n += await self._catch_up(last.astimezone(IST).date(), latest, now)
        return n


# -- GDELT 2.0 events, every 15 minutes ---------------------------------------------------------------
# Column positions in the GDELT 2.0 event export (61 tab-separated columns).
_G = {
    "id": 0,
    "a1": 6,
    "a1c": 7,
    "a2": 16,
    "a2c": 17,
    "root": 28,
    "quad": 29,
    "gold": 30,
    "mentions": 31,
    "articles": 33,
    "tone": 34,
    "geo": 52,
    "geoc": 53,
    "added": 59,
    "url": 60,
}
INDIA = {"IND"}  # CAMEO actor country code
INDIA_GEO = {"IN"}  # FIPS country code of the action location


def parse_gdelt_lastupdate(text: str) -> str | None:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2].endswith(".export.CSV.zip"):
            return parts[2]
    return None


def gdelt_stamp(url: str) -> str:
    return url.rsplit("/", 1)[-1].split(".")[0]


def summarize_gdelt(data: bytes, stamp: str, source: str, severe: float, top: int) -> list[dict[str, Any]]:
    """Aggregate one 15-minute GDELT export into risk-off indicators (veto V3)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        text = z.read(z.namelist()[0]).decode("utf-8", "replace")
    ts = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    events = conflict = india_conflict = 0
    tone_sum = weight = 0.0
    severe_events: list[dict[str, Any]] = []
    for line in text.splitlines():
        c = line.split("\t")
        if len(c) < 61:
            continue
        events += 1
        quad = c[_G["quad"]]
        gold, articles, tone = num(c[_G["gold"]]) or 0.0, int(num(c[_G["articles"]]) or 0), num(c[_G["tone"]])
        if tone is not None and articles:
            tone_sum += tone * articles
            weight += articles
        india = c[_G["a1c"]] in INDIA or c[_G["a2c"]] in INDIA or c[_G["geoc"]] in INDIA_GEO
        if quad == "4":
            conflict += 1
        if quad in ("3", "4") and india:
            india_conflict += 1
        if gold <= severe:
            severe_events.append(
                {
                    "actor1": c[_G["a1"]],
                    "actor2": c[_G["a2"]],
                    "root_code": c[_G["root"]],
                    "goldstein": gold,
                    "articles": articles,
                    "where": c[_G["geo"]],
                    "url": c[_G["url"]],
                    "india": india,
                }
            )
    if not events:
        return []
    severe_events.sort(key=lambda e: (-e["articles"], e["goldstein"]))
    meta = {"events": events, "top_severe": severe_events[:top]}
    return [
        _row("GDELT_CONFLICT_EVENTS", ts, conflict, None, source, meta),
        _row("GDELT_SEVERE_EVENTS", ts, len(severe_events), None, source),
        _row("GDELT_INDIA_CONFLICT", ts, india_conflict, None, source),
        _row("GDELT_AVG_TONE", ts, round(tone_sum / weight, 4) if weight else 0.0, None, source),
    ]


class GdeltDataset(_MacroBase):
    async def run(self, now: datetime) -> int:
        latest = parse_gdelt_lastupdate((await self.ctx.get(self.ctx.cfg.url)).decode("utf-8", "replace"))
        if not latest:
            raise ValueError("GDELT lastupdate.txt: no export file listed")
        latest_ts = datetime.strptime(gdelt_stamp(latest), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        async with self.ctx.sessions() as s:
            last = await repo.macro_last_ts(s, "GDELT_CONFLICT_EVENTS")
        stamps = []
        t = latest_ts
        max_files = int(self.ctx.option("max_catchup_files", 8))
        while len(stamps) < max_files and (last is None or t > last):
            stamps.append(t.strftime("%Y%m%d%H%M%S"))
            t -= timedelta(minutes=15)
            if last is None:
                break  # first run: only the latest file
        total = 0
        for stamp in reversed(stamps):
            data = await self.ctx.get_dated(self.ctx.option("file_url").replace("{stamp}", stamp), now.date())
            if data is None:
                continue
            rows = summarize_gdelt(
                data,
                stamp,
                self.ctx.name,
                float(self.ctx.option("severe_goldstein", -9.0)),
                int(self.ctx.option("top_events", 10)),
            )
            # Each 15-minute file is out a few minutes after its stamp.
            total += await self._store(rows, now, timedelta(minutes=15))
        return total
