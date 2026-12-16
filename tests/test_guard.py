"""Failure handling (milestone 12, HLD §11), pure: the system guard, gap exclusion, health alerts, SNTP."""

from __future__ import annotations

import struct
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.core.config import load_config
from app.core.ntp import NTP_EPOCH, offset_from
from app.db.repos.health import LlmRates, _rates
from app.delivery import alerts
from app.strategy.engine import DayState, TickerInput, decide
from app.strategy.guard import GuardState, pause_reasons
from tests.conftest import ROOT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_strategy import IST, contrib, market, tech

NOW = datetime(2026, 12, 14, 10, 30, tzinfo=IST)


@pytest.fixture(scope="module")
def cfg():
    return load_config(ROOT / "config" / "tradepilot.yaml").config


def ok_kw(**kw):
    base = dict(
        in_session=True, kite_logged_in=True, feed_status="up", feed_detail=None,
        last_candle_at=NOW - timedelta(seconds=40), news_last_ok=[NOW - timedelta(minutes=1), None],
        bias_present=True,
    )  # fmt: skip
    return base | kw


def test_guard_passes_when_all_is_well(cfg):
    assert pause_reasons(cfg, NOW, **ok_kw()) == []


def test_guard_reasons(cfg):
    r = pause_reasons(cfg, NOW, **ok_kw(kite_logged_in=False))
    assert r == ["no Kite session: log in on the System page"]  # feed checks are moot without a session
    r = pause_reasons(cfg, NOW, **ok_kw(feed_status="down", feed_detail="no ticks"))
    assert r == ["live feed down (no ticks)"]
    r = pause_reasons(cfg, NOW, **ok_kw(last_candle_at=NOW - timedelta(minutes=6)))
    assert r == ["no candle closed for 6 min"]
    r = pause_reasons(cfg, NOW, **ok_kw(last_candle_at=None))
    assert r == ["no candle closed today"]
    r = pause_reasons(cfg, NOW, **ok_kw(news_last_ok=[NOW - timedelta(minutes=11), None]))
    assert r == ["no news source polled successfully since 10:19"]
    r = pause_reasons(cfg, NOW, **ok_kw(news_last_ok=[None]))
    assert r == ["no news source polled successfully today"]
    r = pause_reasons(cfg, NOW, **ok_kw(bias_present=False))
    assert r == ["no market bias for today yet"]


def test_guard_grace_after_the_open_and_outside_the_session(cfg):
    early = NOW.replace(hour=9, minute=16)
    assert pause_reasons(cfg, early, **ok_kw(last_candle_at=None, news_last_ok=[early])) == []
    pre = NOW.replace(hour=8, minute=40)
    kw = ok_kw(in_session=False, last_candle_at=None, news_last_ok=[None], feed_status="down")
    assert pause_reasons(cfg, pre, **kw) == []
    g = GuardState(False, ["no Kite session"])
    assert g.reason is None  # outside the session nothing is paused (no runs happen)
    assert GuardState(True, ["a", "b"]).reason == "a; b"


def test_unexplained_gap_is_excluded_and_the_guard_vetoes(cfg):
    def inp(sym, gap, explained=False):
        return TickerInput(sym, 0.8, contrib(), tech(symbol=sym, gap_pct=gap), adv_cr=500.0,
                           gap_explained=explained)  # fmt: skip

    out = {
        d.symbol: d
        for d in decide(
            [inp("GAP", 18.0), inp("SPLIT", -40.0, True), inp("OK", 2.0)],
            market(),
            DayState(),
            cfg.strategy,
            cfg.vetoes,
            IST,
            gap_pct=cfg.guard.unexplained_gap_pct,
        )  # fmt: skip
    }
    assert out["GAP"].status == "excluded" and "unexplained gap +18.0%" in out["GAP"].reason
    assert out["SPLIT"].status == "card" and out["OK"].status != "excluded"
    d = decide([inp("OK", 2.0)], market(guard="no Kite session"), DayState(), cfg.strategy, cfg.vetoes, IST)[
        0
    ]
    assert d.status == "vetoed" and d.reason == "system pause: no Kite session" and d.plan is not None


def test_health_problems(cfg):
    g = cfg.guard
    assert alerts.health_problems(g) == {}
    bad = alerts.health_problems(
        g, guard=["live feed down"], in_session=True, failed_runs=2, clock_offset=-1.6,
        inferred={"rss_a": (40, 4), "rss_b": (40, 1), "tiny": (5, 5)}, db_error="OperationalError",
    )  # fmt: skip
    assert set(bad) == {"guard:cards", "pipeline:failing", "clock:drift", "ts:rss_a", "db"}
    assert "1.6 s ahead" in bad["clock:drift"] and "4 of 40" in bad["ts:rss_a"]
    by_design = alerts.health_problems(g, inferred={"deals": (50, 50)}, inferred_base={"deals": (400, 400)})
    assert by_design == {}  # a source that only gives a date is inferred every day
    assert alerts.health_problems(g, guard=["x"], in_session=False, failed_runs=1, clock_offset=0.4) == {}
    # LLM quality: twice the 30-day average, and at least llm_min_rate
    base, recent = LlmRates(900, 0.05, 0.10), LlmRates(100, 0.12, 0.15)
    assert set(alerts.health_problems(g, llm=(recent, base))) == {"llm:fact_check"}
    assert alerts.health_problems(g, llm=(LlmRates(100, 0.04, 0.0), LlmRates(900, 0.0, 0.0))) == {}
    assert alerts.health_problems(g, llm=(LlmRates(20, 0.9, 0.9), base)) == {}  # too few recent clusters
    r = _rates([(0, True), (1, False), (2, None), (0, True)])
    assert r.n == 4 and r.fact_fail == 0.5 and abs(r.disagree - 1 / 3) < 1e-9 and r.compared == 3


def test_llm_disagreement_needs_comparisons_and_does_not_flap(cfg):
    g = cfg.guard  # alert at 2x the average, end below 1.5x
    base = LlmRates(2000, 0.05, 0.27, 900)
    # 2026-12-16 10:13: 10 of only 15 comparisons in the last 100 clusters ("67%"): noise, no alert
    assert alerts.health_problems(g, llm=(LlmRates(100, 0.05, 0.67, 15), base)) == {}
    bad = alerts.health_problems(g, llm=(LlmRates(100, 0.05, 0.60, 100), base))
    assert (
        set(bad) == {"llm:disagree"} and "60% over the last 100 clusters read by both" in bad["llm:disagree"]
    )
    hovering = LlmRates(100, 0.05, 0.50, 100)  # below 2x (54%), above 1.5x (40.5%)
    assert alerts.health_problems(g, llm=(hovering, base)) == {}  # not raised ...
    assert set(alerts.health_problems(g, llm=(hovering, base), open_keys={"llm:disagree"})) == {
        "llm:disagree"
    }
    recovered = LlmRates(100, 0.05, 0.35, 100)
    assert alerts.health_problems(g, llm=(recovered, base), open_keys={"llm:disagree"}) == {}  # ... ended
    assert "System page" in alerts.kite_reminder_text("http://localhost:8080")


def test_sntp_offset():
    def stamp(t: float) -> bytes:
        sec = int(t)
        return struct.pack("!II", sec + NTP_EPOCH, int((t - sec) * 2**32))

    t1, t4 = 1_000_000.0, 1_000_000.2  # local send / receive
    server = t1 + 0.1 + 2.0  # server clock 2 s ahead, 0.1 s one-way delay
    packet = b"\0" * 32 + stamp(server) + stamp(server)
    assert abs(offset_from(packet, t1, t4) - 2.0) < 1e-3


def test_guard_config_defaults(cfg):
    g = cfg.guard
    assert g.news_silent_min == 10 and g.unexplained_gap_pct == 15 and g.kite_reminder_at.hour == 8
    assert replace(market(), guard=None).guard is None


async def test_health_queries_run_on_the_database(sessions):  # noqa: F811
    from app.db.repos import health as health_repo
    from app.db.repos import strategy as strategy_repo

    async with sessions() as s:
        assert await health_repo.inferred_by_source(s, datetime(2999, 1, 1, tzinfo=IST)) == {}
        recent, base = await health_repo.llm_rates(s, NOW, 100, 30)
        assert recent.n <= 100 and 0 <= recent.fact_fail <= 1 and 0 <= base.disagree <= 1
        runs = await strategy_repo.recent_runs(s, 2)
        assert len(runs) <= 2 and all(r.replay_id is None for r in runs)
        assert await strategy_repo.excluded_today(s, NOW.date().replace(year=2001)) == {}
        assert await strategy_repo.ex_today(s, ["NOPE"], NOW.date(), NOW) == set()
