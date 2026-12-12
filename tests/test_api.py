"""API tests against the local Postgres and Redis; skipped when they are not reachable."""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis

from app.api.auth import LoginThrottle, sign, verify
from app.api.deps import AppState
from app.api.main import app
from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.db.session import make_engine, make_sessionmaker
from app.ingest.calendar import TradingCalendar
from tests.conftest import ROOT


def test_cookie_signature():
    assert verify(sign(2_000_000_000, "s"), "s", now=1_900_000_000)
    assert not verify(sign(2_000_000_000, "s"), "other", now=1_900_000_000)
    assert not verify(sign(1_000, "s"), "s", now=2_000)  # expired
    assert not verify("2000000000.forged", "s", now=1)
    assert not verify(None, "s")


def test_throttle():
    t = LoginThrottle(max_failures=2, window_s=10)
    t.failed(0)
    t.failed(1)
    assert t.blocked(5) and not t.blocked(12)


@pytest.fixture
async def client():
    settings = Settings(dashboard_password=SecretStr("pw"), api_secret=SecretStr("secret"))
    engine = make_engine(settings.database_url)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        async with engine.connect():
            pass
        await redis.ping()
    except Exception:
        await engine.dispose()
        pytest.skip("Postgres or Redis not reachable")
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    sessions = make_sessionmaker(engine)
    app.state.tp = AppState(
        settings, loaded, sessions, redis, SystemClock(), TradingCalendar(), LoginThrottle()
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await redis.aclose()
    await engine.dispose()


async def test_requires_sign_in_with_problem_details(client):
    r = await client.get("/api/v1/health")
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json() == {
        "type": "about:blank",
        "title": "Unauthorized",
        "status": 401,
        "detail": "Sign in required",
    }


async def test_login_and_read_endpoints(client):
    assert (await client.post("/api/v1/auth/login", json={"password": "nope"})).status_code == 401
    r = await client.post("/api/v1/auth/login", json={"password": "pw"})
    assert r.status_code == 200
    assert (
        "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    )

    h = (await client.get("/api/v1/health")).json()
    assert h["status"] in ("ok", "degraded")
    assert {s["name"] for s in h["sources"]} >= {"nse_filings_json", "et_markets"}
    assert [b["broker"] for b in h["brokers"]] == ["kite", "fyers"]

    news = (await client.get("/api/v1/news", params={"limit": 5})).json()
    assert len(news["items"]) <= 5
    if news["items"]:
        assert set(news["items"][0]) >= {"headline", "ts_quality", "source_lag_s"}

    assert (await client.get("/api/v1/news", params={"source_type": "bogus"})).status_code == 422
    assert (await client.get("/api/v1/market/universe")).status_code == 200
    assert (await client.get("/api/v1/market/candles/RELIANCE", params={"interval": "5m"})).status_code == 200
    assert (await client.get("/api/v1/market/candles/RELIANCE", params={"interval": "2m"})).status_code == 422

    await client.post("/api/v1/auth/logout")
    assert (await client.get("/api/v1/auth/me")).json() == {"authenticated": False}
