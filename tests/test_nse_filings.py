import json
from datetime import timedelta

import httpx
import pytest
import respx

from app.core.clock import SimClock
from app.ingest.http_policy import FetchError, PoliteClient
from app.ingest.nse_filings import NseAnnouncementsCollector, parse_announcements
from tests.conftest import FETCHED_AT

URL = "https://www.nseindia.com/api/corporate-announcements"


def rows(fixture_bytes):
    return json.loads(fixture_bytes("nse_ann.json"))


def test_parse_fixture(cfg, fixture_bytes):
    items = parse_announcements(
        rows(fixture_bytes),
        source="nse_filings_json",
        cfg=cfg.sources["nse_filings_json"],
        fetched_at=FETCHED_AT,
        future_tolerance_s=120,
    )
    assert len(items) == 20
    i = items[0]
    assert i.ts_quality == "exchange_exact"
    assert i.symbol == "MAXESTATES" and i.isin == "INE03EI01018"
    assert i.source_category == "Acquisition"
    assert i.source_uid == "106885718"
    assert i.raw["hasXbrl"] is True
    # The body carries NSE's summary of the PDF after the one-line notice: the LLM reads the details.
    notice, summary = i.body.split("\n\n")
    assert notice == i.headline
    assert summary.startswith("Max Estates Limited announced on December 12, 2026")
    no_summary = [x for x, r in zip(items, rows(fixture_bytes), strict=True) if not r.get("voiceSummary")]
    assert all(x.body == x.headline for x in no_summary if x.body)


@pytest.fixture
def collector(cfg):
    clock = SimClock(FETCHED_AT)
    http = PoliteClient(cfg.http, clock)
    return NseAnnouncementsCollector(
        "nse_filings_json", cfg.sources["nse_filings_json"], http, cfg.exchange_json, 120
    )


@respx.mock
async def test_first_poll_catches_up_then_only_new(collector, fixture_bytes):
    latest = rows(fixture_bytes)
    older = [dict(r, seq_id=str(9_000_000 + n)) for n, r in enumerate(latest)]

    days = []

    def handler(request: httpx.Request):
        if "from_date" in request.url.params:
            assert request.url.params["to_date"] == request.url.params["from_date"]  # one day per request
            days.append(request.url.params["from_date"])
            return httpx.Response(200, json=older + latest)
        return httpx.Response(200, json=latest)

    route = respx.get(URL).mock(side_effect=handler)
    first = await collector.poll(FETCHED_AT)
    assert days == ["11-12-2026", "12-12-2026"]  # first run: since a day ago, one request per day
    assert route.call_count == 3
    assert len(first) == 40  # duplicates between the responses removed

    newest = dict(latest[0], seq_id="999999999")
    route.side_effect = lambda req: httpx.Response(200, json=[newest] + latest[:19])
    second = await collector.poll(FETCHED_AT + timedelta(seconds=15))
    assert [i.source_uid for i in second] == ["999999999"]
    assert route.call_count == 4  # no catch-up: the latest page overlaps what was seen


@respx.mock
async def test_restart_after_outage_catches_up_each_day(cfg, fixture_bytes):
    latest = rows(fixture_bytes)
    days = []

    def handler(request: httpx.Request):
        if "from_date" in request.url.params:
            days.append(request.url.params["from_date"])
        return httpx.Response(200, json=latest)

    respx.get(URL).mock(side_effect=handler)
    http = PoliteClient(cfg.http, SimClock(FETCHED_AT))
    c = NseAnnouncementsCollector(
        "nse_filings_json",
        cfg.sources["nse_filings_json"],
        http,
        cfg.exchange_json,
        120,
        last_ok_at=FETCHED_AT - timedelta(days=3),  # PC off since Wednesday
    )
    await c.poll(FETCHED_AT)
    assert days == ["09-12-2026", "10-12-2026", "11-12-2026", "12-12-2026"]


@respx.mock
async def test_403_starts_cooloff(collector):
    respx.get(URL).mock(return_value=httpx.Response(403))
    with pytest.raises(FetchError):
        await collector.poll(FETCHED_AT)
    assert collector.resume_at(FETCHED_AT) == FETCHED_AT + timedelta(seconds=900)
    assert collector.resume_at(FETCHED_AT + timedelta(seconds=901)) is None


@respx.mock
async def test_three_failures_start_cooloff(collector):
    respx.get(URL).mock(return_value=httpx.Response(200, text="<html>maintenance</html>"))
    for n in range(3):
        assert collector.resume_at(FETCHED_AT) is None, n
        with pytest.raises(FetchError):
            await collector.poll(FETCHED_AT)
    assert collector.resume_at(FETCHED_AT) is not None
