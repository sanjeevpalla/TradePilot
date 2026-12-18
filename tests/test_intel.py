"""Daily Market Bias rules (Spec v2 §7.6) and the Global Analyst schedule, pure."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.core.config import BiasInputConfig, load_config
from app.ingest.calendar import TradingCalendar
from app.intel.bias import GEO_REASON, Observation, compute_bias, geo_in_force, input_score
from app.intel.service import next_slot
from app.intel.worker import due_slot, slot_trigger
from tests.conftest import ROOT

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 3, 15, tzinfo=UTC)  # 08:45 IST, a Monday


@pytest.fixture(scope="module")
def cfg():
    return load_config(ROOT / "config" / "tradepilot.yaml").config


def ob(v: float, age_h: float = 1) -> Observation:
    return Observation(v, NOW - timedelta(hours=age_h), "test")


def test_input_score_both_directions():
    up = BiasInputConfig(weight=0.25, bullish=0.5, bearish=-0.5, max_age_h=14)
    assert [input_score(up, v) for v in (0.5, 0.49, -0.5, 0)] == [1, 0, -1, 0]
    vix = BiasInputConfig(weight=0.15, bullish=-5, bearish=8, max_age_h=30)  # bullish is a fall
    assert [input_score(vix, v) for v in (-5, -4.9, 8, 7.9)] == [1, 0, -1, 0]


def test_weights_sum_to_one(cfg):
    assert sum(i.weight for i in cfg.global_analyst.inputs.values()) == pytest.approx(1.0)


def test_bullish_bearish_neutral(cfg):
    ga = cfg.global_analyst
    bull = {"us_futures": ob(0.8), "gift_premium": ob(0.5)}  # 0.25 + 0.25
    r = compute_bias(ga, bull, NOW)
    assert (r.score, r.label, r.risk_off) == (0.5, "bullish", False)
    assert set(r.missing) == {"india_vix", "usd_inr", "brent", "fii_flow"}

    bear = {"us_futures": ob(-0.6), "fii_flow": ob(-2000), "usd_inr": ob(0.4)}  # -0.25 -0.15 -0.10
    r = compute_bias(ga, bear, NOW)
    assert (r.score, r.label) == (-0.5, "bearish")

    r = compute_bias(ga, {"us_futures": ob(0.6), "brent": ob(2.5)}, NOW)  # 0.25 - 0.10
    assert (r.score, r.label) == (0.15, "neutral")
    assert r.inputs["brent"]["score"] == -1


def test_stale_input_scores_zero(cfg):
    r = compute_bias(cfg.global_analyst, {"us_futures": ob(1.0, age_h=20), "gift_premium": ob(0.5)}, NOW)
    assert r.score == 0.25
    assert r.inputs["us_futures"]["missing"] == "stale"
    assert "us_futures" in r.missing


def test_geo_flag_is_a_warning_not_risk_off():
    assert geo_in_force({"severity": "major", "confirmed": True}, [])
    assert not geo_in_force({"severity": "major", "confirmed": False}, [])
    assert geo_in_force({"severity": "major"}, [GEO_REASON])  # a row stored before the change
    assert not geo_in_force(None, ["India VIX up 12.0%"])


def test_risk_off_overrides(cfg):
    ga = cfg.global_analyst
    bull = {"us_futures": ob(0.8), "gift_premium": ob(0.5)}
    r = compute_bias(ga, bull | {"india_vix": ob(12)}, NOW)
    assert r.label == "risk_off" and r.risk_off_reasons == ["India VIX up 12.0%"]
    assert compute_bias(ga, bull, NOW, spx_change=-1.6).label == "risk_off"
    assert compute_bias(ga, bull, NOW, spx_change=-1.4).label == "bullish"
    # a stale VIX spike does not trigger risk-off
    assert not compute_bias(ga, bull | {"india_vix": ob(12, age_h=40)}, NOW).risk_off


SLOTS = [time(8, 45), time(11, 0), time(13, 0)]


def at(h: int, m: int) -> datetime:
    return datetime(2026, 12, 14, h, m, tzinfo=IST)


def test_due_slot_runs_latest_missed_only():
    assert due_slot(at(8, 44), SLOTS, set(), True) is None
    assert due_slot(at(8, 45), SLOTS, set(), True) == time(8, 45)
    assert due_slot(at(9, 0), SLOTS, {slot_trigger(time(8, 45))}, True) is None
    # down from 08:00 to 12:00: the 08:45 slot is skipped, 11:00 runs
    assert due_slot(at(12, 0), SLOTS, set(), True) == time(11, 0)
    assert due_slot(at(12, 0), SLOTS, {"scheduled 11:00"}, True) is None
    assert due_slot(at(12, 0), SLOTS, set(), False) is None  # holiday


def test_next_slot_skips_non_trading_days(cfg):
    cal = TradingCalendar()
    cal.load([date(2026, 12, 15), date(2026, 1, 26)])
    fri = datetime(2026, 12, 11, 14, 0, tzinfo=IST)
    assert next_slot(cfg, cal, fri) == datetime(2026, 12, 14, 8, 45, tzinfo=IST)
    mon = datetime(2026, 12, 14, 13, 30, tzinfo=IST)  # Tue 15th is a holiday
    assert next_slot(cfg, cal, mon) == datetime(2026, 12, 16, 8, 45, tzinfo=IST)


def test_geo_flag_needs_two_runs_in_a_row():
    from app.intel.bias import geo_flag

    # 2026-12-17: one "major" grade among "elevated" ones (08:45, 10:59) no longer turns the market risk-off
    seq = [True, False, False, False, True, False, False]
    hist: list[tuple[bool, bool]] = []
    flags = []
    for g in seq:
        f = geo_flag(g, hist, 2)
        flags.append(f)
        hist.insert(0, (g, f))
    assert flags == [False] * 7
    # the evening's escalation (four "major" runs) turns it on at the second, and off after two calm runs
    hist = []
    flags = []
    for g in [True, True, True, False, True, False, False]:
        f = geo_flag(g, hist, 2)
        flags.append(f)
        hist.insert(0, (g, f))
    assert flags == [False, True, True, True, True, True, False]


def test_geo_flag_without_an_llm_answer_keeps_its_state_and_one_run_is_the_old_rule():
    from app.intel.bias import geo_flag

    assert geo_flag(None, [(True, True)], 2) is True
    assert geo_flag(None, [], 2) is False
    assert geo_flag(True, [], 1) is True and geo_flag(False, [(True, True)], 1) is False
