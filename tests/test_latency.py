"""Latency budget (HLD §10.0), pure: percentiles, trader delay, stages and the chain to the entry."""

from __future__ import annotations

from datetime import datetime, timedelta

from app.core.config import LatencyConfig
from app.metrics import latency as lt
from tests.test_reaction import IST

T0 = datetime(2026, 12, 14, 10, 0, tzinfo=IST)


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def test_percentile_and_trader_delay():
    assert lt.pct([], 0.5) is None
    assert lt.pct([5, 1, 3, 2, 4], 0.5) == 3 and lt.pct(range(1, 101), 0.95) == 95
    cfg = LatencyConfig(min_fills=4, assumed_trader_delay_s=120)
    d = lt.trader_delay([30, 60], cfg)
    assert (d.seconds, d.source, d.fills) == (120, "assumed", 2)
    d = lt.trader_delay([30, 60, 90, 200, -5], cfg)  # a negative gap is a bad match: dropped
    assert (d.seconds, d.source, d.fills) == (90, "measured", 4)


def test_stage_report_against_budgets():
    cfg = LatencyConfig()
    chain = {
        "fetched_at": at(0), "clustered_at": at(1), "researched_at": at(9), "run_started_at": at(10),
        "run_done_at": at(11.5), "sent_at": at(25), "source": "nse_filings_json",
    }  # fmt: skip
    slow = chain | {
        "researched_at": at(30),
        "run_started_at": at(31),
        "run_done_at": at(32),
        "sent_at": at(70),
    }
    rows = {r["stage"]: r for r in lt.stage_report([chain, slow], cfg)}
    assert rows["gatekeeper"]["p50"] == 1 and rows["gatekeeper"]["over_budget"] is False
    assert rows["research"]["p95"] == 29 and rows["research"]["over_budget"] is True
    assert rows["delivery"]["p95"] == 38 and rows["total"]["p95"] == 70 and rows["total"]["over_budget"]
    # a missing timestamp leaves the chain out of that stage only
    rows = {r["stage"]: r for r in lt.stage_report([chain | {"clustered_at": None}], cfg)}
    assert rows["gatekeeper"]["n"] == 0 and rows["total"]["n"] == 1
    src = lt.by_key([chain, slow], "source", "fetched_at", "sent_at", 60)
    assert src == [{"source": "nse_filings_json", "n": 2, "p50": 25.0, "p95": 70.0, "budget_s": 60,
                    "over_budget": True}]  # fmt: skip


def test_segments_cost_in_atr():
    c = {
        "published_at": at(0), "fetched_at": at(20), "sent_at": at(50), "seen_at": at(80),
        "order_ts": at(140), "entry_fill_ts": at(141), "direction": -1, "atr": 2.0,
        "prices": {"published_at": 100.0, "fetched_at": 99.0, "sent_at": 98.0, "seen_at": 98.0,
                   "order_ts": 97.0, "entry_fill_ts": 97.0},
    }  # fmt: skip
    rows = {r["segment"]: r for r in lt.segment_report([c])}
    assert (
        rows["source_lag"]["p50"] == 20 and rows["source_lag"]["move_atr"] == 0.5
    )  # short: the drop ran away
    assert rows["reaction"]["move_atr"] == 0.0 and rows["decision"]["move_atr"] == 0.5
    assert rows["total"]["p50"] == 141 and rows["total"]["move_atr"] == 1.5
    assert lt.segment_report([c | {"atr": None}])[0]["move_atr"] is None
