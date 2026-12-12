import asyncio
import random
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import respx

from app.core.clock import SimClock
from app.ingest.calendar import TradingCalendar, parse_holidays
from app.ingest.health import HealthTracker
from app.ingest.http_policy import (
    BudgetExceeded,
    FetchError,
    PoliteClient,
    RateLimited,
    backoff_delay,
    parse_retry_after,
)
from app.ingest.runner import SourceLoop
from tests.conftest import FETCHED_AT

URL = "https://example.test/feed.xml"


@respx.mock
async def test_conditional_get_and_304(cfg):
    http = PoliteClient(cfg.http, SimClock(FETCHED_AT))
    route = respx.get(URL).mock(
        side_effect=[
            httpx.Response(200, content=b"<rss/>", headers={"ETag": '"abc"'}),
            httpx.Response(304),
        ]
    )
    assert (await http.get("s", URL, budget=10, conditional=True)).content == b"<rss/>"
    res = await http.get("s", URL, budget=10, conditional=True)
    assert res.not_modified
    assert route.calls[1].request.headers["If-None-Match"] == '"abc"'


@respx.mock
async def test_budget_resets_at_ist_midnight(cfg):
    clock = SimClock(datetime(2026, 12, 12, 18, 0, tzinfo=UTC))  # 23:30 IST
    http = PoliteClient(cfg.http, clock)
    respx.get(URL).mock(return_value=httpx.Response(200))
    await http.get("s", URL, budget=1)
    with pytest.raises(BudgetExceeded):
        await http.get("s", URL, budget=1)
    clock.set(datetime(2026, 12, 12, 18, 31, tzinfo=UTC))  # 00:01 IST next day
    await http.get("s", URL, budget=1)


@respx.mock
async def test_429_carries_retry_after(cfg):
    http = PoliteClient(cfg.http, SimClock(FETCHED_AT))
    respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "120"}))
    with pytest.raises(RateLimited) as e:
        await http.get("s", URL, budget=10)
    assert e.value.retry_after_s == 120


def test_retry_after_http_date():
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    assert parse_retry_after("Sat, 12 Dec 2026 10:01:00 GMT", now) == 60


def test_backoff_bounds():
    rng = random.Random(1)
    for failures in range(1, 15):
        d = backoff_delay(failures, 5, 900, rng)
        nominal = min(900, 5 * 2 ** (failures - 1))
        assert 0.5 * nominal <= d < 1.5 * nominal


def test_calendar(fixture_bytes):
    import json

    rows = parse_holidays(json.loads(fixture_bytes("nse_holidays.json")), "CM", FETCHED_AT)
    assert any(r["date"] == date(2026, 1, 26) and r["description"] == "Republic Day" for r in rows)
    cal = TradingCalendar()
    cal.load([r["date"] for r in rows])
    assert not cal.is_trading_day(date(2026, 1, 26))  # Republic Day (Monday)
    assert not cal.is_trading_day(date(2026, 12, 12))  # Saturday
    assert cal.is_trading_day(date(2026, 12, 14))  # Monday


class FlakyCollector:
    def __init__(self, cfg, errors):
        self.name = "et_markets"
        self.cfg = cfg
        self.errors = list(errors)

    async def poll(self, now):
        if self.errors:
            raise self.errors.pop(0)
        return []


class NullStore:
    async def save(self, items):
        return []


async def test_runner_backoff_health_and_recovery(cfg):
    clock = SimClock(datetime(2026, 12, 14, 4, 0, tzinfo=UTC))  # Monday 09:30 IST, session tier
    cal = TradingCalendar()
    cal.load([date(2026, 1, 26)])
    health = HealthTracker(None, stale_after=3)
    c = FlakyCollector(cfg.sources["et_markets"], [FetchError("boom")] * 3)
    loop = SourceLoop(c, NullStore(), health, cal, cfg, clock, asyncio.Event())

    delays = [await loop.step() for _ in range(3)]
    assert all(d >= 60 for d in delays)  # never faster than the session interval
    assert health.states["et_markets"].status == "stale"

    assert await loop.step() == 60
    assert health.states["et_markets"].status == "ok"

    clock.set(clock.now() + timedelta(hours=8))  # 17:30 IST: off-hours tier
    assert await loop.step() == 300
