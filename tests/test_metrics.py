"""Metrics (milestone 8), pure: costs, performance, gates, baselines, vetoes, kill switch, replay schedule."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from app.core.config import CostsConfig, GatesConfig, KillSwitchConfig, StrategyConfig, load_config
from app.metrics.baselines import Cand, Pick, Rejected, outcome_of, random_picks, rules, select, veto_value
from app.metrics.costs import Trade, charges, default_qty, net_r
from app.metrics.killswitch import Closed, should_pause
from app.metrics.stats import Outcome, breakdown, by_month, gates, perf
from app.replay.engine import candle_closes, schedule
from tests.conftest import ROOT
from tests.test_reaction import IST

C = CostsConfig()
SC = StrategyConfig()
D0 = date(2026, 12, 14)


def test_charges_zerodha_intraday():
    # Long 100 shares 1000 -> 1010, one exit: brokerage 20 + 20 (0.03% of 1 lakh = 30, capped at 20)
    c = charges(C, 1, 1000, 1010, 100, 1)
    turnover = 100_000 + 101_000
    exch, sebi = turnover * 0.00297 / 100, turnover * 10 / 1e7
    expect = 40 + exch + sebi + 101_000 * 0.025 / 100 + 100_000 * 0.003 / 100 + (40 + exch + sebi) * 0.18
    assert c == pytest.approx(expect)
    # a small order pays 0.03%, not Rs 20
    assert charges(C, 1, 100, 101, 10, 1) < 2


def test_net_r_after_slippage_and_costs():
    # R = 10 per share, 100 shares: Rs 1000 risk
    win = net_r(C, Trade(1, 1000, 10, 100, 2.0, "target"))
    slip = 0.0005 * (1000 + 1020) / 10
    assert 2.0 - slip - 0.2 < win < 2.0 - slip  # costs ~ Rs 140 = 0.14 R
    assert net_r(C, Trade(1, 1000, 10, 100, -1.0, "sl")) < -1.0
    assert net_r(C, Trade(1, 1000, 10, 100, 0.0, "expired")) == 0.0
    assert default_qty(500_000, 0.75, 10) == 375


def o(day: int, r: float, key: str = "") -> Outcome:
    return Outcome(D0 + timedelta(days=day), "X", 1, r, "target" if r > 0 else "sl", key)


def test_perf_drawdown_profit_factor_and_months():
    p = perf([o(0, 2), o(1, -1), o(2, -1), o(3, -1), o(4, 3)])
    assert p.trades == 5 and p.wins == 2 and p.win_rate == 0.4
    assert p.expectancy == pytest.approx(0.4) and p.profit_factor == pytest.approx(5 / 3, abs=1e-3)
    assert p.max_drawdown == 3 and p.max_consecutive_losses == 3 and p.total_r == 2
    assert p.equity[-1] == ((D0 + timedelta(days=4)).isoformat(), 2.0)
    assert perf([]).expectancy is None
    cells = breakdown([o(0, 1, "trending"), o(1, -1, "range"), o(2, 2, "trending")])
    assert cells["trending"].trades == 2 and cells["range"].expectancy == -1
    assert list(by_month([o(0, 1), o(30, 1)])) == ["2026-12", "2027-01"]


def test_gates():
    g = GatesConfig()
    outs = [o(i, 1.0 if i % 2 else -0.5) for i in range(120)]  # +0.25 R a trade
    p = perf(outs)
    months = by_month(outs)
    res = {x.name: x.passed for x in gates(g, p, months, perf([o(0, 0.1)]))}
    assert res == {"Sample size": True, "Expectancy after costs": True, "Profit factor": True,
                   "Max drawdown": True, "Stability": True, "Beats technical-only": True}  # fmt: skip
    res = {x.name: x.passed for x in gates(g, perf(outs[:10]), by_month(outs[:10]), None)}
    assert not res["Sample size"] and not res["Stability"] and not res["Beats technical-only"]


def plan(direction: int, entry: float = 100.0) -> dict:
    return {
        "entry_low": entry - 1,
        "entry_high": entry,
        "r": 2.0,
        "sl": entry - 2,
        "targets": [entry + 4, entry + 5],
    }


def cand(
    sym: str, minute: int, s: float, t: float, *, react="confirming", rvol=1.0, day=D0, out=None, grade="A"
):
    ts = datetime.combine(day, time(10, minute), IST)
    outs = out or {1: ("target", 1.5), -1: ("sl", -1.0)}
    return Cand(ts, day, sym, s, t, 0.6 * s + 0.4 * t, grade, react, "trending", rvol,
                {1: plan(1), -1: plan(-1)}, outs)  # fmt: skip


def test_baseline_selection_and_scorers():
    r = rules(SC)
    cs = [
        cand("A", 0, 0.5, 0.3), cand("B", 0, 0.6, -0.5),  # B: news up, chart down
        cand("A", 5, 0.5, 0.3), cand("C", 5, -0.4, -0.3, react="contradicting", rvol=2.0),
        cand("D", 5, 0.1, 0.9),
    ]  # fmt: skip
    champ = select(cs, r["A, no vetoes"], 1)
    assert [(p.cand.symbol, p.direction) for p in champ] == [("A", 1), ("C", -1)]
    sent = select(cs, r["Sentiment only"], 1)
    assert [(p.cand.symbol, p.direction) for p in sent] == [("B", 1), ("C", -1)]
    tech = select(cs, r["Technical only"], 1)
    assert [(p.cand.symbol, p.direction) for p in tech] == [("A", 1), ("B", -1)]
    assert [p.cand.symbol for p in select(cs, r["B: reaction-gated"], 1)] == ["A"]
    fade = select(cs, r["D: fade (report only)"], 1)
    assert [(p.cand.symbol, p.direction) for p in fade] == [("C", 1)]
    # outcome after costs, in the chosen direction
    out = outcome_of(Pick(cs[0], 1), C, SC)
    assert out is not None and out.status == "target" and 1.3 < out.r < 1.5 and out.gross_r == 1.5
    assert outcome_of(Pick(cand("E", 0, 0.5, 0.3, out={1: ("expired", 0.0)}), 1), C, SC) is None


def test_random_baseline_is_reproducible():
    cs = [cand(s, 0, 0.5, 0.3) for s in "ABCDEFG"]
    t = [cs[0].ts]
    a, b = random_picks(cs, t, 7), random_picks(cs, t, 7)
    assert [(p.cand.symbol, p.direction) for p in a] == [(p.cand.symbol, p.direction) for p in b]
    assert len(a) == 1 and random_picks(cs, [cs[0].ts + timedelta(minutes=1)], 7) == []


def test_veto_value_counts_a_setup_once():
    rows = [
        Rejected(D0, "A", 1, 3, "liquidity", "target", 2.0, plan(1)) for _ in range(5)
    ]  # 5 runs, one setup
    rows += [Rejected(D0, "B", 1, 3, "liquidity", "expired", 0.0, plan(1))]
    rows += [Rejected(D0, "C", -1, 7, "time", None, None, None)]
    v = {x.n: x for x in veto_value(rows, C, SC, review_min=1, review_avg=0.1)}
    assert v[3].rejections == 2 and v[3].entered == 1 and v[3].avg_r is not None and v[3].avg_r > 1.8
    assert v[3].review  # its rejected setups won: reviewed
    assert v[7].rejections == 1 and v[7].entered == 0 and v[7].avg_r is None and not v[7].review


def test_kill_switch_triggers():
    k = KillSwitchConfig()
    win, loss = Closed(1.0, "target"), Closed(-1.0, "sl")
    assert should_pause([win] * 10, k)[0] is None
    assert "in a row" in should_pause([win, loss, loss, loss, loss, loss], k)[0]
    reason, m = should_pause([Closed(0.2, "target"), Closed(-0.5, "force_exit")] * 10, k)
    assert reason and "rolling expectancy" in reason and m["window"] == 20
    assert (
        should_pause([Closed(-0.5, "force_exit")] * 5, k)[0] is None
    )  # fewer than 20: no expectancy trigger
    reason, _ = should_pause([Closed(5, "target")] + [Closed(-1, "sl"), Closed(-1, "force_exit")] * 5, k)
    assert reason and "drawdown" in reason
    assert should_pause([loss] * 6, KillSwitchConfig(enabled=False))[0] is None


def test_replay_schedule():
    cfg = load_config(ROOT / "config" / "tradepilot.yaml").config
    closes = candle_closes(cfg, D0)
    assert closes[0] == datetime(2026, 12, 14, 9, 20, 3, tzinfo=IST) and len(closes) == 75
    news = [(datetime(2026, 12, 14, 10, 1, 7, 500, tzinfo=IST), {"A"}),
            (datetime(2026, 12, 14, 10, 1, 7, 900, tzinfo=IST), {"B"}),
            (closes[3] - timedelta(seconds=1), {"C"})]  # fmt: skip
    runs = schedule(closes, news)
    scoped = [(t, sc) for t, k, sc in runs if k == "new_cluster"]
    assert scoped == [(datetime(2026, 12, 14, 10, 1, 8, tzinfo=IST), {"A", "B"})]  # C falls on a candle close
    assert len(runs) == 76 and [t for t, *_ in runs] == sorted(t for t, *_ in runs)
