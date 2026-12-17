"""Broker token check, early-login warning and Telegram alerts for anything down (HLD §11, §12).

The token check uses a fake session store (the real broker_session table holds the trader's tokens) and
respx for the broker; the recorded result is tested on a row of a made-up broker, removed afterwards.
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

import httpx
import pytest
import respx
from sqlalchemy import delete

from app.core.clock import IST
from app.core.logging import LOG_ALERTS_KEY, alert_payload
from app.db.models import BrokerSession
from app.db.repos import market as market_repo
from app.delivery import alerts, watchdog
from app.ingest import broker_check
from app.ingest.service import broker_status
from app.ingest.sessions import ValidSession
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

KITE = "https://api.kite.trade"
NOW = datetime(2026, 12, 16, 8, 40, tzinfo=IST)


def test_early_login_window():
    safe = time(7, 30)
    assert broker_check.early_login(datetime(2026, 12, 16, 6, 1, tzinfo=IST), safe)
    assert broker_check.early_login(datetime(2026, 12, 16, 7, 29, tzinfo=IST), safe)
    assert not broker_check.early_login(datetime(2026, 12, 16, 7, 30, tzinfo=IST), safe)
    assert not broker_check.early_login(datetime(2026, 12, 16, 5, 59, tzinfo=IST), safe)  # expires at 06:00
    assert not broker_check.early_login(datetime(2026, 12, 15, 20, 0, tzinfo=IST), safe)


def test_early_warning_clears_once_the_token_works_at_the_open():
    safe = time(7, 30)
    login = datetime(2026, 12, 17, 6, 11, tzinfo=IST)
    at = lambda h, m: datetime(2026, 12, 17, h, m, tzinfo=IST)  # noqa: E731
    assert broker_check.early_risk(login, safe, None, None)  # not checked yet
    assert broker_check.early_risk(login, safe, at(8, 0), None)  # works before the open: not proven
    assert not broker_check.early_risk(login, safe, at(10, 1), None)  # works after the open
    assert broker_check.early_risk(login, safe, at(10, 1), at(9, 0))  # refused
    late = datetime(2026, 12, 17, 7, 45, tzinfo=IST)
    assert not broker_check.early_risk(late, safe, None, None)  # not an early login


@dataclass
class FakeStore:
    sess: ValidSession | None
    checks: list[tuple] = field(default_factory=list)

    async def load(self, broker, now):
        return self.sess

    async def record_check(self, session_id, now, rejected, detail=None):
        self.checks.append((session_id, rejected, detail))


@respx.mock
async def test_check_token_ok_rejected_no_answer(cfg):
    settings = type("S", (), {"kite_api_key": "key", "fyers_client_id": "cid"})()
    store = FakeStore(ValidSession("tok", "ZF0001", NOW + timedelta(hours=20), 42, NOW))
    route = respx.get(f"{KITE}/user/profile")

    route.mock(return_value=httpx.Response(200, json={"status": "success", "data": {"user_id": "ZF0001"}}))
    r = await broker_check.check_token(store, settings, cfg, "kite", NOW)
    assert r.status == "ok" and store.checks[-1] == (42, False, None)
    assert route.calls[-1].request.headers["Authorization"] == "token key:tok"

    refused = "Incorrect `api_key` or `access_token`."
    body = {"status": "error", "error_type": "TokenException", "message": refused}
    route.mock(return_value=httpx.Response(403, json=body))
    r = await broker_check.check_token(store, settings, cfg, "kite", NOW)
    assert r.status == "rejected" and store.checks[-1] == (42, True, refused)

    n = len(store.checks)
    route.mock(side_effect=httpx.ConnectError("no network"))
    r = await broker_check.check_token(store, settings, cfg, "kite", NOW)
    assert r.status == "error" and len(store.checks) == n  # nothing recorded: try again next time

    fy = respx.get(f"{cfg.fyers.api}/profile").mock(
        return_value=httpx.Response(401, json={"s": "error", "message": "Could not authenticate the user"})
    )
    r = await broker_check.check_token(store, settings, cfg, "fyers", NOW)
    assert r.status == "rejected" and fy.called

    assert (await broker_check.check_token(FakeStore(None), settings, cfg, "kite", NOW)).status == "none"


async def test_recorded_check_and_broker_status(sessions, cfg):  # noqa: F811
    broker = "zz_test"
    login = datetime(2026, 12, 16, 6, 1, tzinfo=IST)
    async with sessions.begin() as s:
        await s.execute(delete(BrokerSession).where(BrokerSession.broker == broker))
        await market_repo.save_broker_session(s, broker, "enc", "U1", login, login + timedelta(hours=24))
    try:
        async with sessions() as s:
            row = await market_repo.broker_session_status(s, broker)
            st = await broker_status(s, broker, NOW, cfg)
        assert st.valid and st.checked_at is None and st.rejected_at is None
        assert not st.early  # only Kite logins are flagged

        first = NOW
        async with sessions.begin() as s:
            await market_repo.record_broker_check(s, row.id, first, True, "Incorrect access_token")
            await market_repo.record_broker_check(s, row.id, first + timedelta(minutes=10), True, "again")
        async with sessions() as s:
            st = await broker_status(s, broker, NOW + timedelta(minutes=20), cfg)
        assert not st.valid and st.rejected_at == first and st.check_detail == "again"  # first refusal kept
        async with sessions() as s:  # after expiry a refusal no longer matters
            st = await broker_status(s, broker, login + timedelta(hours=25), cfg)
        assert st.rejected_at is None and not st.valid

        async with sessions.begin() as s:  # a later check that works clears it
            await market_repo.record_broker_check(s, row.id, NOW + timedelta(minutes=30), False)
        async with sessions() as s:
            st = await broker_status(s, broker, NOW + timedelta(minutes=31), cfg)
        assert st.valid and st.rejected_at is None and st.checked_at is not None
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(BrokerSession).where(BrokerSession.broker == broker))


def _problems(**over):
    kw = dict(
        sources=[], feed={"status": "up"}, kite_logged_in=True, workers={},
        local=datetime(2026, 12, 16, 8, 40, tzinfo=IST), trading_day=True,
        market_open=time(9, 15), market_close=time(15, 30), kite_check_at=time(9, 0),
    )  # fmt: skip
    return alerts.problems(**(kw | over))


def test_rejected_token_ingestor_and_api_alerts():
    assert _problems() == {}
    bad = _problems(kite_logged_in=False, rejected={"kite": "Incorrect `api_key` or `access_token`."},
                    dashboard_url="http://localhost:8080")  # fmt: skip
    # before 09:00 too, and not also reported as "not logged in"
    assert set(bad) == {"broker:kite"}
    assert "token rejected" in bad["broker:kite"] and "http://localhost:8080/system" in bad["broker:kite"]
    assert "No live market data" in bad["broker:kite"]
    late = _problems(
        kite_logged_in=False, rejected={"kite": None}, local=datetime(2026, 12, 16, 9, 5, tzinfo=IST)
    )
    assert "token rejected" in late["broker:kite"]  # the rejection wins over "not logged in"
    assert "Fyers backup" in _problems(rejected={"fyers": "x"})["broker:fyers"]
    assert "ingestor" in _problems(ingestor_age_s=400)["worker:ingestor"]
    assert _problems(ingestor_age_s=60) == {}
    assert "not answering" in _problems(api_error="ConnectError")["api"]


def test_backup_and_delivery_watchdog_problems():
    assert "failed" in alerts.backup_problems({"status": "failed", "error": "pg_dump <x>"})["backup"]
    assert "&lt;x&gt;" in alerts.backup_problems({"status": "failed", "error": "pg_dump <x>"})["backup"]
    assert "stale" in alerts.backup_problems({"status": "stale"})["backup"]
    assert alerts.backup_problems({"status": "ok"}) == alerts.backup_problems({"status": "unknown"}) == {}
    assert "worker:delivery" in alerts.delivery_problems(600, 180)
    assert alerts.delivery_problems(30, 180) == alerts.delivery_problems(None, 180) == {}


def _record(level=logging.ERROR, exc=False, **extra):
    rec = logging.LogRecord("app.gatekeeper.worker", level, __file__, 1, "nlp-service %s", ("down",),
                            sys.exc_info() if exc else None)  # fmt: skip
    for k, v in extra.items():
        setattr(rec, k, v)
    return rec


def test_alert_payload_filters_and_text():
    assert alert_payload(_record()) is None  # not flagged
    assert alert_payload(_record(level=logging.INFO, alert=True)) is None  # a trade card log, not a fault
    assert alert_payload(_record(alert=True, notify=False)) is None  # a dedicated alert covers it
    p = alert_payload(_record(alert=True, error="ConnectError"))
    assert p["msg"] == "nlp-service down" and p["error"] == "ConnectError"
    try:
        raise ValueError("bad batch")
    except ValueError:
        p2 = alert_payload(_record(alert=True, exc=True))
    assert p2["error"] == "ValueError: bad batch"
    text = alerts.log_alert_text(p)
    assert text.startswith("⚠️ <b>gatekeeper</b>: nlp-service down") and "<code>ConnectError</code>" in text
    assert alerts.log_alert_key(p) == alerts.log_alert_key(p | {"error": "other", "ts": "x"})  # same message
    assert alerts.log_alert_key(p) != alerts.log_alert_key(p | {"msg": "other"})


class ListRedis:
    def __init__(self, items):
        self.lists = {LOG_ALERTS_KEY: list(items)}

    def pipeline(self):
        r, ops = self, []

        class P:
            def lrange(self, k, a, b):
                ops.append(("r", k))

            def delete(self, k):
                ops.append(("d", k))

            async def execute(self):
                out = []
                for op, k in ops:
                    out.append(list(r.lists.get(k, [])) if op == "r" else r.lists.pop(k, None) is not None)
                return out

        return P()


async def test_take_log_alerts_drains_queue():
    r = ListRedis([json.dumps({"logger": "app.llm.client", "msg": "LLM key rejected"}), "not json"])
    assert await alerts.take_log_alerts(r) == [{"logger": "app.llm.client", "msg": "LLM key rejected"}]
    assert await alerts.take_log_alerts(r) == []


class WatchRedis:
    def __init__(self, beat):
        self.beat, self.h = beat, {}

    async def get(self, k):
        return self.beat

    async def hgetall(self, k):
        return dict(self.h.get(k, {}))

    def pipeline(self):
        r, ops = self, []

        class P:
            def delete(self, k):
                ops.append(("d", k, None))

            def hset(self, k, mapping):
                ops.append(("h", k, mapping))

            async def execute(self):
                for op, k, m in ops:
                    if op == "d":
                        r.h.pop(k, None)
                    else:
                        r.h[k] = dict(m)

        return P()


class FakeNotifier:
    def __init__(self):
        self.sent: list[str] = []

    async def once(self, key, text, ttl_s=0):
        self.sent.append(text)
        return True


async def test_watchdog_reports_delivery_down_then_recovered(cfg, monkeypatch, tmp_path):
    import time as _t

    settings = type("S", (), {"backup_status_path": tmp_path / "none.json"})()
    clock = type("C", (), {"now": staticmethod(lambda: NOW)})()
    r, n = WatchRedis(str(int(_t.time()) - 900)), FakeNotifier()
    await watchdog.check_once(r, cfg, settings, clock, n)
    assert len(n.sent) == 1 and "pipeline worker is <b>down</b>" in n.sent[0]
    await watchdog.check_once(r, cfg, settings, clock, n)
    assert len(n.sent) == 1  # once per problem
    r.beat = str(int(_t.time()))
    await watchdog.check_once(r, cfg, settings, clock, n)
    assert n.sent[-1].startswith("✅ recovered") and watchdog.BAD_KEY not in r.h


def test_early_login_note(cfg):
    from app.ingest.broker_login import early_login_note

    note = early_login_note(cfg)
    assert "07:30" in note and "10 min" in note and "Telegram" in note


@pytest.mark.parametrize("url", ["", None])
async def test_api_check_skipped_without_url(url):
    from app.delivery.worker import _api_error

    assert await _api_error(url or "") is None
