"""API tests against the local Postgres and Redis; skipped when they are not reachable."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import delete

from app.api.auth import LoginThrottle, sign, verify
from app.api.deps import AppState
from app.api.main import app
from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.db.session import make_engine, make_sessionmaker
from app.ingest import broker_login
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
    # Broker keys are blanked so the tests never depend on (or use) the real ones in .env.
    settings = Settings(
        dashboard_password=SecretStr("pw"),
        api_secret=SecretStr("secret"),
        kite_api_key="",
        kite_api_secret=SecretStr(""),
        fyers_client_id="",
        fyers_secret_key=SecretStr(""),
    )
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
    assert isinstance(h["market_open"], bool) and (h["trading_day"] or not h["market_open"])

    news = (await client.get("/api/v1/news", params={"limit": 5})).json()
    assert len(news["items"]) <= 5
    if news["items"]:
        assert set(news["items"][0]) >= {"headline", "ts_quality", "source_lag_s"}

    assert (await client.get("/api/v1/news", params={"source_type": "bogus"})).status_code == 422
    assert (await client.get("/api/v1/market/universe")).status_code == 200
    assert (await client.get("/api/v1/market/candles/RELIANCE", params={"interval": "5m"})).status_code == 200
    assert (await client.get("/api/v1/market/candles/RELIANCE", params={"interval": "2m"})).status_code == 422
    down = (await client.get("/api/v1/data/downtime")).json()
    assert set(down) == {"running_since", "last_seen_at", "downtimes"}

    assert set(h["gatekeeper"]) >= {"status", "backlog", "by_kind_24h", "unmapped_categories"}
    events = (await client.get("/api/v1/events", params={"limit": 3, "material_only": True})).json()
    assert len(events["items"]) <= 3
    if events["items"]:
        e = events["items"][0]
        assert e["latest"]["materiality"] > 0 and e["scope"] in ("stock", "macro")
        detail = (await client.get(f"/api/v1/events/{e['id']}")).json()
        assert detail["versions"][-1]["version"] == detail["latest"]["version"]
        assert all(i["cluster_id"] == e["id"] for i in detail["items"])
    assert (await client.get("/api/v1/events/999999999")).status_code == 404
    assert (await client.get("/api/v1/events", params={"scope": "bogus"})).status_code == 422

    assert set(h["researcher"]) >= {"status", "pending", "by_grade_24h", "llm_mode"}
    sent = (await client.get("/api/v1/sentiment", params={"min_abs": 0.1})).json()
    assert set(sent) == {"as_of", "items"}
    for t in sent["items"]:
        assert abs(t["s"]) >= 0.1 and -1 <= t["s"] <= 1 and t["contributions"]
    past = (await client.get("/api/v1/sentiment", params={"as_of": "2001-01-01T00:00:00Z"})).json()
    assert past["items"] == []
    assert (await client.get("/api/v1/sentiment", params={"min_abs": 2})).status_code == 422
    assert set(h["global_analyst"]) >= {"status", "runs_today", "next_run_at"}
    bias = (await client.get("/api/v1/bias/today", params={"as_of": "2001-01-01T05:00:00Z"})).json()
    assert bias["trading_day"] == "2001-01-01" and bias["latest"] is None and bias["runs"] == []
    watch = (await client.get("/api/v1/watchlist/today", params={"day": "2001-01-01"})).json()
    assert watch["built"] is False and watch["items"] == [] and watch["as_of"].startswith("2001-01-01T09:05")
    today = (await client.get("/api/v1/watchlist/today")).json()
    assert set(today) >= {"trading_day", "built", "bias_label", "no_trade", "items"}
    assert set(h["strategy"]) >= {"status", "runs_today", "cards_today"}
    assert set(h["delivery"]) >= {"status", "telegram", "open_cards", "unmatched_fills", "alerts_open"}
    old_cards = (await client.get("/api/v1/cards", params={"day": "2001-01-01"})).json()
    assert old_cards == {"trading_day": "2001-01-01", "cards": []}
    assert (await client.get("/api/v1/cards/999999999")).status_code == 404
    assert (await client.post("/api/v1/cards/999999999/seen")).status_code == 404
    assert (await client.get("/api/v1/candidates", params={"day": "2001-01-01"})).json() == []
    assert (await client.get("/api/v1/candidates", params={"status": "bogus"})).status_code == 422
    assert (await client.get("/api/v1/pipeline/runs", params={"day": "2001-01-01"})).json() == []
    jr = await client.get("/api/v1/journal", params={"start": "2001-01-01", "end": "2001-01-02"})
    assert jr.status_code == 200 and jr.json() == []
    assert (
        await client.get("/api/v1/journal", params={"start": "2001-02-01", "end": "2001-01-01"})
    ).status_code == 422
    assert (await client.get("/api/v1/journal/trades", params={"day": "2001-01-01"})).json() == []
    assert (await client.get("/api/v1/cards/999999999/journal")).status_code == 404
    assert (await client.get("/api/v1/cards/999999999/debrief")).status_code == 404
    assert (await client.put("/api/v1/cards/999999999/journal", json={"taken": True})).status_code == 404
    link = await client.post("/api/v1/journal/trades/kite/nope/link", json={"card_id": None})
    assert link.status_code == 404
    rng = {"start": "2001-01-01", "end": "2001-01-31"}
    perf = (await client.get("/api/v1/metrics/performance", params=rng)).json()
    assert perf["cards"] == 0 and perf["performance"]["trades"] == 0 and len(perf["gates"]) == 6
    assert not any(g["passed"] for g in perf["gates"])
    base = (await client.get("/api/v1/metrics/baselines", params=rng)).json()
    assert {"System (cards)", "Technical only", "Sentiment only", "Random"} <= set(base["scorers"])
    assert (await client.get("/api/v1/metrics/vetoes", params=rng)).json() == []
    assert "regime" in (await client.get("/api/v1/metrics/breakdowns", params=rng)).json()["groups"]
    bad = await client.get("/api/v1/metrics/performance", params={"start": "2001-02-01", "end": "2001-01-01"})
    assert bad.status_code == 422
    lat = (await client.get("/api/v1/metrics/latency", params={"days": 7})).json()
    assert lat["days"] == 7 and [x["stage"] for x in lat["stages"]][-1] == "total"
    assert lat["trader_delay"]["source"] in ("assumed", "measured") and len(lat["segments"]) == 6
    assert (await client.get("/api/v1/metrics/latency", params={"days": 0})).status_code == 422
    ks = (await client.get("/api/v1/strategy/state")).json()
    assert set(ks) >= {"paused", "rolling", "enabled"}
    prom = await client.get("/metrics")
    assert prom.status_code == 200 and prom.headers["content-type"].startswith("text/plain")
    body = prom.text
    assert "tp_feed_up" in body and "tp_guard_paused" in body and "tp_pipeline_runs_today" in body
    gd = (await client.get("/api/v1/strategy/guard")).json()
    assert set(gd) == {"in_session", "paused", "reasons", "checked_at"} and isinstance(gd["reasons"], list)
    if not ks["paused"]:
        assert (
            await client.post("/api/v1/strategy/resume", json={"note": "reviewed it all"})
        ).status_code == 409
    assert (await client.post("/api/v1/strategy/resume", json={"note": "short"})).status_code == 422
    assert (await client.post("/api/v1/replays", json={"start": "2999-01-01"})).status_code == 422
    q = await client.post(
        "/api/v1/replays", json={"start": "2001-01-01", "end": "2001-01-02", "note": "api test"}
    )
    assert (
        q.status_code == 202
        and q.json()["status"] == "queued"
        and q.headers["location"].endswith(str(q.json()["job_id"]))
    )
    rid = q.json()["job_id"]
    try:
        assert (await client.get(f"/api/v1/replays/{rid}")).json()["start_day"] == "2001-01-01"
        assert any(r["id"] == rid for r in (await client.get("/api/v1/replays")).json())
        assert (await client.post(f"/api/v1/replays/{rid}/cancel")).json()["status"] == "cancelled"
        assert (await client.post(f"/api/v1/replays/{rid}/cancel")).status_code == 409
        assert (await client.get("/api/v1/cards", params={"day": "2001-01-01", "replay_id": rid})).json()[
            "cards"
        ] == []
    finally:
        from sqlalchemy import delete

        from app.db.models import Replay

        async with app.state.tp.sessions.begin() as s:
            await s.execute(delete(Replay).where(Replay.id == rid))
    assert (await client.get("/api/v1/replays/999999999")).status_code == 404
    reg = (await client.get("/api/v1/regime", params={"as_of": "2001-01-01T05:00:00Z"})).json()
    assert reg["label"] == "unknown" and reg["event_day"] is False
    assert (await client.get("/api/v1/events/999999999/reaction")).status_code == 404
    # card reviews (M9)
    assert isinstance(
        (await client.get("/api/v1/reviews", params={"status": "all", "limit": 5})).json(), list
    )
    assert (await client.get("/api/v1/reviews", params={"status": "nope"})).status_code == 422
    summ = (
        await client.get("/api/v1/reviews/summary", params={"start": "2001-01-01", "end": "2001-01-31"})
    ).json()
    assert summ["pending"] == 0 and "normal_variance" in [c["key"] for c in summ["causes"]["loss"]]
    assert (await client.put("/api/v1/reviews/999999999", json={"cause": "as_stated"})).status_code == 404
    # champion and challenger (M9b): read-only and rejected calls only; nothing is proposed here
    learned = (await client.get("/api/v1/config/learned")).json()
    keys = {x["key"]: x for x in learned["learnable"]}
    assert keys["strategy.s_weight"]["base"] == 0.6 and "strategy.risk_pct" not in keys
    bad = await client.post("/api/v1/proposals", json={"changes": {"strategy.capital": 1}, "reason": "nope"})
    assert bad.status_code == 422 and "not learnable" in bad.json()["detail"]
    assert isinstance((await client.get("/api/v1/proposals", params={"status": "all"})).json(), list)
    assert isinstance((await client.get("/api/v1/refit")).json(), dict)
    note = {"note": "api test"}
    assert (await client.post("/api/v1/proposals/999999999/approve", json=note)).status_code == 404
    assert (await client.post("/api/v1/proposals/999999999/reject", json=note)).status_code == 404
    gone = await client.post("/api/v1/config/restore", json={"model_version_id": 999999999, "note": "x y z"})
    assert gone.status_code == 404
    # evaluation set and alpha decay (M10): read-only and rejected calls only
    assert "order_win" in [x["key"] for x in (await client.get("/api/v1/eval/event-types")).json()]
    assert isinstance((await client.get("/api/v1/eval/queue", params={"n": 3})).json(), list)
    assert "metrics" in (await client.get("/api/v1/eval/report")).json()
    assert (await client.get("/api/v1/eval/alpha-decay", params={"month": "2026-13"})).status_code == 422
    assert "too_fast" in (await client.get("/api/v1/eval/alpha-decay")).json()
    lbl = {"cluster_id": 999999999, "version": 1, "symbol": "X", "direction": 1, "event_type": "order_win",
           "materiality": "low"}  # fmt: skip
    assert (await client.post("/api/v1/eval/labels", json=lbl)).status_code == 404
    old = await client.get("/api/v1/market/technicals/INFY", params={"as_of": "2001-01-01T05:00:00Z"})
    assert old.status_code == 404

    await client.post("/api/v1/auth/logout")
    assert (await client.get("/api/v1/auth/me")).json() == {"authenticated": False}


async def _sign_in(client) -> None:
    assert (await client.post("/api/v1/auth/login", json={"password": "pw"})).status_code == 200


def _with_kite_keys() -> None:
    st = app.state.tp
    st.settings = st.settings.model_copy(
        update={
            "kite_api_key": "testkey",
            "kite_api_secret": SecretStr("testsecret"),
            "token_key": SecretStr(Fernet.generate_key().decode()),
        }
    )


async def test_broker_login_needs_sign_in_and_keys(client):
    assert (await client.post("/api/v1/broker/kite/login")).status_code == 401
    await _sign_in(client)
    h = (await client.get("/api/v1/health")).json()
    assert [b["configured"] for b in h["brokers"]] == [False, False]
    r = await client.post("/api/v1/broker/kite/login")
    assert r.status_code == 503 and "TP_KITE_API_KEY" in r.json()["detail"]
    assert (await client.post("/api/v1/broker/zerodha/login")).status_code == 422


async def test_broker_login_round_trip(client, monkeypatch):
    await _sign_in(client)
    _with_kite_keys()
    url = (await client.post("/api/v1/broker/kite/login")).json()["url"]
    q = parse_qs(urlsplit(url).query)
    assert q["api_key"] == ["testkey"] and q["v"] == ["3"]
    state = parse_qs(q["redirect_params"][0])["state"][0]

    seen = {}

    async def fake_exchange(settings, cfg, sessions, broker, code, now):
        seen.update(broker=broker, code=code)
        return broker_login.LoginResult(broker, "AB1234", datetime(2030, 1, 1, tzinfo=UTC))

    monkeypatch.setattr(broker_login, "exchange", fake_exchange)
    cb = "/api/v1/broker/kite/callback"
    params = {"request_token": "rt1", "action": "login", "status": "success", "state": state}

    r = await client.get(cb, params=params)  # no cookie needed: the state is the proof
    assert r.status_code == 303
    assert parse_qs(urlsplit(r.headers["location"]).query) == {
        "broker": ["kite"],
        "login": ["ok"],
        "user": ["AB1234"],
    }
    assert seen == {"broker": "kite", "code": "rt1"}

    # The state is single use, and a login that the dashboard did not start is refused.
    for p in (params, {**params, "state": "forged"}, {"request_token": "rt2"}):
        r = await client.get(cb, params=p)
        back = parse_qs(urlsplit(r.headers["location"]).query)
        assert back["login"] == ["error"] and "not started from the dashboard" in back["detail"][0]
    assert seen["code"] == "rt1"

    # A state minted for Kite cannot complete a Fyers login.
    url = (await client.post("/api/v1/broker/kite/login")).json()["url"]
    state = parse_qs(parse_qs(urlsplit(url).query)["redirect_params"][0])["state"][0]
    r = await client.get("/api/v1/broker/fyers/callback", params={"auth_code": "x", "state": state})
    assert parse_qs(urlsplit(r.headers["location"]).query)["login"] == ["error"]


async def test_broker_early_login_and_token_check(client, monkeypatch):
    from app.ingest import service as ingest_service

    assert (await client.post("/api/v1/broker/kite/check")).status_code == 401
    await _sign_in(client)
    _with_kite_keys()
    url = (await client.post("/api/v1/broker/kite/login")).json()["url"]
    state = parse_qs(parse_qs(urlsplit(url).query)["redirect_params"][0])["state"][0]

    async def early_exchange(settings, cfg, sessions, broker, code, now):
        return broker_login.LoginResult(broker, "AB1234", datetime(2030, 1, 1, tzinfo=UTC), early=True)

    monkeypatch.setattr(broker_login, "exchange", early_exchange)
    r = await client.get("/api/v1/broker/kite/callback", params={"request_token": "rt", "state": state})
    assert parse_qs(urlsplit(r.headers["location"]).query)["early"] == ["1"]

    async def fake_check(sessions, settings, cfg, broker, now):
        return ingest_service.CheckResult(broker, "rejected", "Incorrect `api_key` or `access_token`.")

    monkeypatch.setattr(ingest_service, "check_broker_token", fake_check)
    r = await client.post("/api/v1/broker/kite/check")
    assert r.status_code == 200
    assert r.json() == {
        "broker": "kite",
        "status": "rejected",
        "detail": "Incorrect `api_key` or `access_token`.",
    }
    assert (await client.post("/api/v1/broker/zerodha/check")).status_code == 422


def test_cards_websocket_needs_sign_in():
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    settings = Settings(api_secret=SecretStr("secret"))
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    app.state.tp = AppState(settings, loaded, None, None, SystemClock(), TradingCalendar(), LoginThrottle())  # type: ignore[arg-type]
    tc = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as e, tc.websocket_connect("/ws/cards") as ws:
        ws.receive_json()
    assert e.value.code == 4401


def test_cards_websocket_streams_card_events():
    import time as _t

    import redis as sync_redis
    from fastapi.testclient import TestClient

    from app.api.auth import COOKIE, sign
    from app.delivery.deliver import CARD_EVENTS

    settings = Settings(api_secret=SecretStr("secret"))
    try:
        sync = sync_redis.Redis.from_url(settings.redis_url, decode_responses=True)
        sync.ping()
    except Exception:
        pytest.skip("Redis not reachable")
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    redis = Redis.from_url(settings.redis_url, decode_responses=True)  # used only on the TestClient loop
    app.state.tp = AppState(settings, loaded, None, redis, SystemClock(), TradingCalendar(), LoginThrottle())  # type: ignore[arg-type]
    tc = TestClient(app, cookies={COOKIE: sign(int(_t.time()) + 600, "secret")})
    with tc.websocket_connect("/ws/cards") as ws:
        sync.xadd(CARD_EVENTS, {"type": "status", "card_id": "123", "symbol": "TEST", "status": "tp1",
                                "price": "101.5"})  # fmt: skip
        msg = ws.receive_json()
    assert msg == {"type": "status", "card_id": 123, "symbol": "TEST", "status": "tp1", "price": 101.5}
    sync.close()


async def test_entity_review_decisions(client):
    from app.db.models import EntityReview

    tag = f"test_api_{uuid.uuid4().hex[:8]}"
    now = datetime.now(UTC)
    st = app.state.tp
    async with st.sessions.begin() as s:
        rows = [
            EntityReview(kind="link", method="llm", symbol="HYUNDAI", alias=f"Hyundai {tag}", created_at=now),
            EntityReview(kind="link", method="llm_failed", candidates=["TATASTEEL", "TATAPOWER"],
                         alias=None, created_at=now),
            EntityReview(kind="alias", method="suggest", symbol="INFY", alias=f"Infy {tag}", created_at=now),
        ]  # fmt: skip
        s.add_all(rows)
        await s.flush()
        llm_id, failed_id, alias_id = (r.id for r in rows)
    try:
        await _sign_in(client)
        got = (await client.get("/api/v1/entities/reviews", params={"limit": 1000})).json()
        assert {llm_id, failed_id, alias_id} <= {r["id"] for r in got["reviews"]} and got["pending"][
            "link"
        ] >= 2
        url = "/api/v1/entities/reviews/{}".format
        r = await client.post(url(llm_id), json={"decision": "approve", "symbol": "TATASTEEL"})
        assert r.status_code == 422  # an LLM link is approved as it is
        r = await client.post(url(failed_id), json={"decision": "approve", "symbol": "INFY"})
        assert r.status_code == 422  # not a candidate
        r = await client.post(url(failed_id), json={"decision": "approve", "symbol": "TATAPOWER"})
        assert r.status_code == 200 and (r.json()["status"], r.json()["symbol"]) == ("approved", "TATAPOWER")
        assert r.json()["add_alias"] is False
        r = await client.post(url(alias_id), json={"decision": "approve", "alias": "  I "})
        assert r.status_code == 422
        r = await client.post(url(alias_id), json={"decision": "approve", "alias": f"Infy  {tag} "})
        assert r.status_code == 200 and r.json()["alias"] == f"Infy {tag}" and r.json()["add_alias"]
        assert (await client.post(url(alias_id), json={"decision": "reject"})).status_code == 409
        r = await client.post(url(llm_id), json={"decision": "reject"})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
        aliases = (await client.get("/api/v1/entities/aliases")).json()
        assert {"symbol": "INFY", "alias": f"Infy {tag}"}.items() <= next(
            a for a in aliases if a["alias"] == f"Infy {tag}"
        ).items()
        assert (await client.post(url(10**15), json={"decision": "reject"})).status_code == 404
    finally:
        async with st.sessions.begin() as s:
            await s.execute(delete(EntityReview).where(EntityReview.id.in_([llm_id, failed_id, alias_id])))
