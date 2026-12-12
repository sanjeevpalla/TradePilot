"""Outage recovery: every source works out its own gap and fills it (real payloads in tests/fixtures)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

from app.core.clock import IST
from app.ingest import exchange_data as ex
from app.ingest import macro
from app.ingest.candles import Bar
from app.ingest.catchup import FeedCatchup, google_news_queries, parse_news_sitemap
from app.ingest.extra_sources import NseLargeDealsCollector, deal_uid, history_to_snapshot, parse_large_deals
from app.ingest.http_policy import FetchError, FetchResult
from app.ingest.option_repair import gap_grid, option_contracts, pick_strikes, rebuild_rows
from app.ingest.rss import RssCollector
from app.ingest.types import RawItem
from tests.conftest import FIXTURES


def _bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _json(name: str):
    return json.loads(_bytes(name))


class FakeHttp:
    """PoliteClient stand-in: URL substring -> body. Records the calls."""

    def __init__(self, routes: dict[str, bytes]):
        self.routes = routes
        self.calls: list[tuple[str, dict | None]] = []

    async def get(self, source, url, *, budget, params=None, headers=None, conditional=False):
        self.calls.append((url, params))
        for key, body in self.routes.items():
            if key in url:
                return FetchResult(status=200, content=body)
        raise FetchError("HTTP 404", 404)


# -- news feeds ---------------------------------------------------------------------------------------
def test_parse_news_sitemap():
    entries = parse_news_sitemap(_bytes("et_news_sitemap.xml"))
    assert len(entries) == 5
    e = entries[0]
    assert e.url.startswith("https://economictimes.indiatimes.com/") and e.title
    assert e.published.startswith("2026-12-12T") and e.published.endswith("+05:30")


def test_google_news_queries_one_per_day():
    since = datetime(2026, 12, 10, 22, 0, tzinfo=IST)
    now = datetime(2026, 12, 12, 9, 0, tzinfo=IST)
    qs = google_news_queries("site:ndtvprofit.com", since, now)
    assert qs == [
        "site:ndtvprofit.com after:2026-12-11 before:2026-12-13",
        "site:ndtvprofit.com after:2026-12-10 before:2026-12-12",
        "site:ndtvprofit.com after:2026-12-09 before:2026-12-11",
    ]


async def test_sitemap_catchup_filters_section_time_and_known(cfg):
    src = cfg.sources["et_markets"]
    empty = b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
    http = FakeHttp({"sitemap-today": _bytes("et_news_sitemap.xml"), "sitemap-yesterday": empty})
    entries = [e for e in parse_news_sitemap(_bytes("et_news_sitemap.xml")) if "/markets/" in e.url]
    known_url = entries[0].url

    async def known(source, since):
        return {known_url}, set()

    now = datetime(2026, 12, 13, 0, 0, tzinfo=IST)
    c = FeedCatchup("et_markets", src, src.catchup, http, 300, known)
    items = await c.fetch(now - timedelta(days=2), now, [])
    urls = {i.url for i in items}
    assert known_url not in urls  # already stored
    assert all("/markets/" in u for u in urls) and len(items) == len(entries) - 1
    i = items[0]
    assert i.source_uid == i.url and i.ts_quality == "feed" and i.fetched_at == now
    assert i.raw["via"] == "sitemap" and i.published_at <= now
    # a gap starting after every entry finds nothing
    assert await c.fetch(now, now, []) == []


async def test_google_news_catchup_strips_publisher(cfg):
    src = cfg.sources["ndtv_profit"]
    http = FakeHttp({"news.google.com": _bytes("google_news_ndtv.xml")})
    now = datetime(2026, 12, 13, 0, 0, tzinfo=IST)
    items = await FeedCatchup("ndtv_profit", src, src.catchup, http, 300, None).fetch(
        now - timedelta(days=3), now, []
    )
    assert items and all(i.source_uid.startswith("gn:") for i in items)
    assert not any(i.headline.endswith("NDTV Profit") for i in items)
    assert len(http.calls) == 4  # one query per calendar day of the gap


class _StubCatchup:
    def __init__(self, fail: bool = False):
        self.calls: list[datetime] = []
        self.fail = fail

    async def fetch(self, since, now, seen):
        self.calls.append(since)
        if self.fail:
            raise FetchError("sitemap down")
        return [
            RawItem(
                source="et_markets",
                source_type="news",
                source_uid="https://x/markets/recovered",
                headline="Recovered headline",
                published_at=since + timedelta(minutes=10),
                fetched_at=now,
                ts_quality="feed",
            )
        ]


async def test_rss_detects_gap_and_catches_up(cfg):
    src = cfg.sources["et_markets"]
    feed = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
      <item><title>A</title><link>https://x/a</link><pubDate>Sat, 12 Dec 2026 09:00:00 +0000</pubDate></item>
      <item><title>B</title><link>https://x/b</link><pubDate>Sat, 12 Dec 2026 08:00:00 +0000</pubDate></item>
    </channel></rss>"""
    http = FakeHttp({"rssfeeds": feed})
    now = datetime(2026, 12, 12, 9, 5, tzinfo=UTC)

    # Polled a minute ago and the feed reaches back: no catch-up.
    stub = _StubCatchup()
    c = RssCollector("et_markets", src, http, 300, catchup=stub, last_ok_at=now - timedelta(minutes=1))
    assert len(await c.poll(now)) == 2 and stub.calls == []

    # Last poll at 06:00, oldest feed item 08:00: items may have scrolled out -> catch up from 05:55.
    c = RssCollector(
        "et_markets", src, http, 300, catchup=stub, last_ok_at=datetime(2026, 12, 12, 6, tzinfo=UTC)
    )
    items = await c.poll(now)
    assert stub.calls == [datetime(2026, 12, 12, 5, 55, tzinfo=UTC)] and len(items) == 3

    # A failed catch-up keeps the gap open for the next poll.
    bad = _StubCatchup(fail=True)
    c = RssCollector(
        "et_markets", src, http, 300, catchup=bad, last_ok_at=datetime(2026, 12, 12, 6, tzinfo=UTC)
    )
    assert len(await c.poll(now)) == 2
    await c.poll(now + timedelta(minutes=1))
    assert len(bad.calls) == 2

    # First run ever: nothing to catch up.
    first = RssCollector("et_markets", src, http, 300, catchup=stub, last_ok_at=None)
    assert not first.has_gap([], now)


# -- NSE deals ---------------------------------------------------------------------------------------
def test_deal_ids_match_between_snapshot_and_history():
    snap = _json("nse_largedeal.json")["BULK_DEALS_DATA"][0]  # ARIHANT bought 6928762 AFIL at 9.63
    hist = history_to_snapshot("bulk_deals", _json("nse_deals_history_bulk_deals.json")["data"])[
        "BULK_DEALS_DATA"
    ]
    same = next(r for r in hist if r["buySell"] == "BUY" and r["clientName"].startswith("ARIHANT"))
    assert deal_uid(snap, "Bulk deal") == deal_uid(same, "Bulk deal")
    assert deal_uid(snap, "Bulk deal") != deal_uid(snap, "Block deal")


def test_history_deals_are_backfill_stamped(cfg):
    data = history_to_snapshot("short_selling", _json("nse_deals_history_short_selling.json")["data"])
    now = datetime(2026, 12, 12, 10, tzinfo=UTC)
    items = parse_large_deals(
        data, source="nse_deals", cfg=cfg.sources["nse_deals"], fetched_at=now, backfilled=True
    )
    i = items[0]
    assert i.source_category == "Short selling" and i.symbol == "ADANIENT"
    assert i.ts_quality == "backfill_assumed" and i.fetched_at == now
    assert i.published_at == datetime(2026, 12, 8, 18, 0, tzinfo=IST)


async def test_deals_collector_reads_missed_days_from_history(cfg):
    http = FakeHttp(
        {
            "snapshot-capital-market-largedeal": _bytes("nse_largedeal.json"),
            "historicalOR": _bytes("nse_deals_history_bulk_deals.json"),
        }
    )
    now = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)  # Monday morning; last poll Thursday
    c = NseLargeDealsCollector(
        "nse_deals", cfg.sources["nse_deals"], http, datetime(2026, 12, 10, 12, tzinfo=UTC)
    )
    items = await c.poll(now)
    hist = [p for u, p in http.calls if "historicalOR" in u]
    assert [p["optionType"] for p in hist] == ["bulk_deals", "block_deals", "short_selling"]
    assert hist[0]["from"] == "10-12-2026" and hist[0]["to"] == "13-12-2026"
    assert any(i.ts_quality == "backfill_assumed" for i in items)
    http.calls.clear()
    await c.poll(now + timedelta(minutes=15))  # same day: snapshot only
    assert not [u for u, _ in http.calls if "historicalOR" in u]


# -- exchange / macro ---------------------------------------------------------------------------------
def test_fo_ban_archive_file():
    day, symbols = ex.parse_fo_ban(_bytes("nse_fo_secban_archive.csv").decode())
    assert day == date(2026, 12, 11) and symbols == ["AMBUJACEM", "APLAPOLLO", "KAYNES", "MANAPPURAM", "SAIL"]


def test_nsdl_archive_has_each_reporting_date():
    rows = macro.parse_nsdl_fpi_archive(
        (FIXTURES / "nsdl_fpi_archive.html").read_text(encoding="utf-8"), "nsdl_fpi"
    )
    days = sorted({r["ts"].astimezone(IST).date() for r in rows})
    assert days == [date(2026, 12, d) for d in (1, 2, 3, 4)]
    first = {r["instrument"]: r["value"] for r in rows if r["ts"].astimezone(IST).date() == date(2026, 12, 1)}
    assert first["FPI_EQUITY_NET_CR"] == 10146.09
    assert first["FPI_DEBT_GENERAL_NET_CR"] == -152.79
    assert first["FPI_TOTAL_NET_CR"] == 5054.65
    # the month-to-date total after the last day is not taken as that day's total
    last = {r["instrument"]: r["value"] for r in rows if r["ts"].astimezone(IST).date() == date(2026, 12, 4)}
    assert abs(last["FPI_TOTAL_NET_CR"]) < 100_000


def test_yahoo_bars_complete_only_with_session_change():
    data = _json("yahoo_chart_es_5d.json")
    res = data["chart"]["result"][0]
    last_bar = datetime.fromtimestamp(res["timestamp"][-1], tz=UTC)
    rows = macro.parse_yahoo_bars(data, "SP500_FUT", "yahoo_quotes", last_bar + timedelta(minutes=2))
    assert rows and all(r["ts"] < last_bar for r in rows)  # the open bar is left out
    assert len({r["ts"].date() for r in rows}) >= 3  # 5 days of history
    assert all(r["change_pct"] is not None for r in rows[-10:])
    assert rows == sorted(rows, key=lambda r: r["ts"])


def test_yahoo_range_reaches_last_value():
    now = datetime(2026, 12, 12, 10, tzinfo=UTC)
    assert macro.yahoo_range(None, now) == "1d"
    assert macro.yahoo_range(now - timedelta(minutes=10), now) == "1d"
    assert macro.yahoo_range(now - timedelta(days=2), now) == "5d"
    assert macro.yahoo_range(now - timedelta(days=9), now) == "1mo"


# -- option chain repair ------------------------------------------------------------------------------
def _ist(h: int, m: int) -> datetime:
    return datetime(2026, 12, 11, h, m, tzinfo=IST)


def test_gap_grid_only_inside_gaps(cfg):
    day = date(2026, 12, 11)
    stamps = [_ist(9, 18) + timedelta(minutes=3 * k) for k in range(20)]  # 09:18 .. 10:15
    stamps += [_ist(14, 0) + timedelta(minutes=3 * k) for k in range(30)]  # 14:00 .. 15:27
    until = _ist(16, 0)
    grid = gap_grid(stamps, day, cfg.session, 180, until)
    assert grid[0] == _ist(10, 18) and grid[-1] == _ist(13, 57)
    assert all(b - a == timedelta(minutes=3) for a, b in zip(grid, grid[1:], strict=False))
    assert gap_grid([], day, cfg.session, 900, until)[0] == _ist(9, 30)  # whole day missed
    assert gap_grid(stamps, day, cfg.session, 180, _ist(10, 0)) == []  # nothing missed before 10:00


def test_pick_strikes():
    strikes = [float(s) for s in range(25000, 27001, 50)]
    got = pick_strikes(strikes, 25960, 26040, 2)
    assert got == [25900.0, 25950.0, 26000.0, 26050.0, 26100.0]


def test_option_contracts_from_kite_dump():
    def row(kind: str, expiry: str, strike: str, token: str, sym: str) -> dict[str, str]:
        seg = "NFO-FUT" if kind == "FUT" else "NFO-OPT"
        return {
            "segment": seg,
            "instrument_type": kind,
            "name": "NIFTY",
            "expiry": expiry,
            "strike": strike,
            "instrument_token": token,
            "tradingsymbol": sym,
            "lot_size": "65",
        }

    dump = [
        row("CE", "2026-12-15", "26000", "101", "NIFTY26D1526000CE"),
        row("PE", "2026-12-15", "26000", "102", "NIFTY26D1526000PE"),
        row("FUT", "2026-12-29", "0", "103", "NIFTY26DECFUT"),
    ]
    got = option_contracts(dump)
    assert list(got) == [("NIFTY", date(2026, 12, 15))]
    assert {c.side for c in got[("NIFTY", date(2026, 12, 15))]} == {"CE", "PE"}


def _bar(ts: datetime, c: float, volume: int, oi: int) -> Bar:
    return Bar("X", "1m", ts.astimezone(UTC), c, c, c, c, volume, oi, "kite")


def test_rebuild_rows_in_contracts_with_change_in_oi():
    day = date(2026, 12, 11)
    prev = datetime(2026, 12, 10, 15, 29, tzinfo=IST)
    ce = [_bar(prev, 100, 0, 650_000)] + [
        _bar(_ist(9, 15) + timedelta(minutes=k), 101 + k, 65, 650_000 + 650 * k) for k in range(10)
    ]
    bars = {(26000.0, "CE"): ce}
    underlying = [(_ist(9, 15) + timedelta(minutes=k), 26000.0 + k) for k in range(10)]
    rows = rebuild_rows("NIFTY", date(2026, 12, 15), day, [_ist(9, 20)], bars, 65, underlying)
    assert len(rows) == 1
    r = rows[0]
    # at 09:20 the last closed bar is 09:19 (k=4)
    assert r["ce_ltp"] == 105 and r["ce_oi"] == (650_000 + 2600) // 65
    assert r["ce_chg_oi"] == 2600 // 65 and r["ce_volume"] == 5 * 65 // 65
    assert r["underlying_value"] == 26004.0 and r["source"] == "kite"
    assert r["pe_oi"] is None and r["ce_iv"] is None
