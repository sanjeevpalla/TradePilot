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

    def handler(request: httpx.Request):
        if "from_date" in request.url.params:
            assert request.url.params["to_date"] == "12-12-2026"
            return httpx.Response(200, json=older + latest)
        return httpx.Response(200, json=latest)

    route = respx.get(URL).mock(side_effect=handler)
    first = await collector.poll(FETCHED_AT)
    assert route.call_count == 2  # latest-20, then the date-range catch-up
    assert len(first) == 40  # duplicates between the two responses removed

    newest = dict(latest[0], seq_id="999999999")
    route.side_effect = lambda req: httpx.Response(200, json=[newest] + latest[:19])
    second = await collector.poll(FETCHED_AT + timedelta(seconds=15))
    assert [i.source_uid for i in second] == ["999999999"]
    assert route.call_count == 3  # no catch-up: the latest page overlaps what was seen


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
