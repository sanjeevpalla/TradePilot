"""Strategy layer (Spec v2 §9-10), pure: battle plan, sizing, conviction, vetoes, selection."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.core.config import EventWindow, StrategyConfig, VetoConfig, load_config
from app.quant.indicators import daily_levels
from app.quant.score import TechScore
from app.quant.service import Technicals
from app.research.sentiment import Contribution
from app.strategy.engine import DayState, TickerInput, conviction_for, decide, why_template
from app.strategy.plan import battle_plan, entry_start, pool_slots, position_size, tick_round
from app.strategy.vetoes import MarketState, TickerState, run_vetoes
from tests.conftest import ROOT

IST = ZoneInfo("Asia/Kolkata")
T = datetime(2026, 12, 14, 10, 30, tzinfo=IST)


@pytest.fixture(scope="module")
def cfg():
    return load_config(ROOT / "config" / "tradepilot.yaml").config


def tech(**kw) -> Technicals:
    base = dict(
        symbol="ABC",
        as_of=T,
        bar_ts=T - timedelta(minutes=5),
        price=1002.0,
        session_open=995.0,
        vwap=999.0,
        ema9=1000.0,
        ema21=997.0,
        rsi=60.0,
        atr=4.0,
        rvol=1.2,
        rs_pct=0.5,
        gap_pct=0.2,
        opening_range=(1001.0, 994.0),  # (high, low), as indicators.opening_range gives it
        oi_state="long_buildup",
        levels=daily_levels(1015.0, 985.0, 995.0),
        swing_high=1004.0,
        swing_low=996.0,
        score=TechScore(0.6, {}),
        notes=[],
    )
    base.update(kw)
    return Technicals(**base)


def contrib(grade="A", headline="Order win of Rs 500 crore") -> Contribution:
    return Contribution(1, 1, headline, "order_win", 1, 0.7, 1.0, 1.0, 0.7, grade, 10)


def market(**kw) -> MarketState:
    base = dict(
        t=T, bias_label="bullish", stops_today=0, loss_r_today=0.0, nifty_adx5=25.0, first_hour_range_pct=0.6
    )
    base.update(kw)
    return MarketState(**base)


# -- battle plan and size ---------------------------------------------------------------------------------


def test_pullback_plan_long(cfg):
    p = battle_plan(tech(), 1, 1002.0, T, cfg.strategy.plan, IST)
    assert p.setup == "pullback" and (p.entry_low, p.entry_high) == (999.0, 1000.0)
    # worst fill 1000; 1000 - 1.5 ATR = 994; swing low 996 - 0.4 = 995.6 is tighter
    assert p.sl == 995.6 and p.r == pytest.approx(4.4)
    # ladder 2R, 2.5R, ...: 1008.8, 1011, 1013.2; pivot 998.33: R1 1011.67 is the first level ahead (CPR top
    # 1000 is behind the price), past TP1, so the ladder stops at the last step before it
    assert p.targets == [1008.8, 1011.0] and p.targets_basis == "R1 at 2.7R" and p.blocked_by is None
    assert p.valid_until == T + timedelta(minutes=45)
    assert p.entry_from == T + timedelta(minutes=5)  # a card at 10:30:00: its own candle closes at 10:35


def test_entry_opens_when_the_card_candle_closes():
    at = datetime(2026, 12, 15, 9, 35, 2, tzinfo=IST)  # a 09:35 candle-close run
    assert entry_start(at, 5, IST) == at.replace(minute=40, second=0)
    news = datetime(2026, 12, 15, 9, 47, 45, tzinfo=IST)  # a news run mid-candle
    assert entry_start(news, 5, IST) == news.replace(minute=50, second=0)
    assert entry_start(news, 15, IST) == news.replace(hour=10, minute=0, second=0)
    assert entry_start(news, 0, IST) == news  # off: at once
    utc = at.astimezone(ZoneInfo("UTC"))  # the same instant whatever the input zone
    assert entry_start(utc, 5, IST) == at.replace(minute=40, second=0)


def test_breakout_plan_and_short_mirror(cfg):
    p = battle_plan(tech(rvol=2.0), 1, 1002.0, T, cfg.strategy.plan, IST)
    assert p.setup == "breakout" and p.entry_low == 1001.0 and p.entry_high == pytest.approx(1001.8)
    s = battle_plan(
        tech(ema9=995.0, ema21=998.0, vwap=997.0, swing_high=1003.0), -1, 994.0, T, cfg.strategy.plan, IST
    )
    assert s.setup == "pullback" and (s.entry_low, s.entry_high) == (995.0, 997.0)
    assert s.sl == pytest.approx(1001.0) and s.r == pytest.approx(
        6.0
    )  # 995 + 1.5 ATR; swing 1003.4 is looser
    # TP1 at 2R = 983, but PDL 985 sits before it: veto 11 rejects this one
    assert s.blocked_by == "PDL at 1.7R" and s.targets == [983.0] and s.targets_basis == "S1 at 2.2R"


def test_breakout_needs_price_above_the_opening_range_high(cfg):
    """SUNPHARMA 14 Dec 10:20: price 1980 inside the opening range 1957.3-1995.8 on RVOL 11. It is not a
    breakout (the zone was put at the range low, 23 below the price, with TP1 under the price); it is a
    pullback to VWAP / EMA9, and a breakout only once the price is above the range high."""
    t = tech(price=1980.0, session_open=1957.3, vwap=1976.1, ema9=1969.8, ema21=1960.5, atr=8.75, rvol=11.1,
             opening_range=(1995.8, 1957.3), swing_low=1952.5, swing_high=1995.8,
             levels=daily_levels(1939.0, 1912.0, 1931.7))  # fmt: skip
    p = battle_plan(t, 1, 1980.0, T, cfg.strategy.plan, IST)
    assert p.setup == "pullback" and (p.entry_low, p.entry_high) == (1969.8, 1976.1)
    p = battle_plan(t, 1, 1998.0, T, cfg.strategy.plan, IST)
    assert p.setup == "breakout" and p.entry_low == 1995.8 and p.entry_high > 1995.8
    s = battle_plan(t, -1, 1950.0, T, cfg.strategy.plan, IST)
    assert s.setup == "breakout" and s.entry_high == 1957.3 and s.entry_low < 1957.3


def test_open_ladder_and_validity_end(cfg):
    p = battle_plan(tech(levels=None), 1, 1002.0, T.replace(hour=14, minute=50), cfg.strategy.plan, IST)
    assert p.targets_basis == "max 6" and p.targets == [1008.8, 1011.0, 1013.2, 1015.4, 1017.6, 1019.8]
    assert p.valid_until == T.replace(hour=15, minute=15)  # never past the forced exit


def test_level_before_tp1_is_rejected(cfg):
    k = ticker(cfg)
    k = replace(k, plan=replace(k.plan, blocked_by="R1 at 1.4R"))
    res = chain(cfg, k=k)
    assert last(res) == (11, "reject") and res[-1].reason == "R1 at 1.4R blocks TP1 at 2R"


def test_position_size(cfg):
    sc = cfg.strategy.model_copy(update={"capital": 500_000})
    p = battle_plan(tech(), 1, 1002.0, T, sc.plan, IST)
    s = position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None)
    assert s.qty == 852 and s.capped_by == "risk"  # 3750 / 4.4
    assert position_size(p, 1, "Medium", sc, reduced=True, avg_5m_value=None).qty == 426
    assert position_size(p, 1, "High", sc, reduced=False, avg_5m_value=10_000_000).qty == 100  # 1% of 1 cr
    assert (
        position_size(
            p, 1, "High", sc.model_copy(update={"mis_leverage": 0.5}), reduced=False, avg_5m_value=None
        ).capped_by
        == "margin"
    )
    assert tick_round(995.62, 0.05, "down") == 995.6 and tick_round(995.61, 0.05, "up") == 995.65
    # capital pool: what open trades leave of it caps the position value; no pool keeps free None
    assert s.free is None
    pooled = position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None, free=300_000)
    assert pooled.capped_by == "capital" and pooled.free == 300_000
    assert pooled.qty == 300_000 // p.entry_high and pooled.qty * p.entry_high <= 300_000
    big = position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None, free=5_000_000)
    assert big.qty == 852 and big.capped_by == "risk"
    assert position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None, free=-10.0).qty == 0
    # pool split: the card's share caps it; what open trades leave wins when it is smaller
    half = position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None, free=500_000, share=250_000)
    assert half.capped_by == "pool_share" and half.qty == 250_000 // p.entry_high
    tight = position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None, free=100_000, share=250_000)
    assert tight.capped_by == "capital" and tight.qty == 100_000 // p.entry_high
    roomy = position_size(p, 1, "Medium", sc, reduced=False, avg_5m_value=None, free=5e6, share=2e6)
    assert roomy.capped_by == "risk" and roomy.qty == 852


def test_pool_slots(cfg):
    sc = cfg.strategy
    assert pool_slots(sc.model_copy(update={"card_limit": "taken", "max_taken": 2})) == 2
    assert pool_slots(sc.model_copy(update={"card_limit": "per_side", "cards_per_side": 1})) == 2
    assert pool_slots(sc.model_copy(update={"card_limit": "taken", "max_taken": 3})) == 3


# -- vetoes ------------------------------------------------------------------------------------------------


def ticker(cfg, **kw) -> TickerState:
    t = kw.pop("tech", tech())
    p = battle_plan(t, kw.get("direction", 1), t.price, T, cfg.strategy.plan, IST)
    base = dict(symbol="ABC", direction=1, score=0.7, tech=t, plan=p, price=t.price, adv_cr=500.0)
    base.update(kw)
    return TickerState(**base)


def chain(cfg, m=None, k=None, vc=None):
    return run_vetoes(m or market(), k or ticker(cfg), vc or cfg.vetoes, cfg.strategy, IST)


def last(res):
    return (res[-1].n, res[-1].action)


def test_clean_chain_passes_all_eleven(cfg):
    res = chain(cfg)
    assert [r.n for r in res] == list(range(1, 12)) and all(r.action == "pass" for r in res)


def test_each_veto_rejects(cfg):
    assert last(chain(cfg, market(t=T.replace(hour=9, minute=20)))) == (1, "reject")
    assert last(chain(cfg, market(t=T.replace(hour=13, minute=31)))) == (1, "reject")
    assert last(chain(cfg, market(stops_today=2))) == (2, "reject")
    assert last(chain(cfg, market(bias_label="risk_off"))) == (3, "reject")
    rbi = cfg.vetoes.model_copy(
        update={"event_windows": [EventWindow(at=T + timedelta(minutes=20), label="RBI")]}
    )
    assert last(chain(cfg, vc=rbi)) == (5, "reject")
    assert last(chain(cfg, k=ticker(cfg, results_today=True))) == (5, "reject")
    budget = cfg.vetoes.model_copy(update={"event_windows": [
        EventWindow(at=T - timedelta(minutes=90), until=T - timedelta(minutes=10), label="Budget")
    ]})  # fmt: skip
    assert last(chain(cfg, vc=budget)) == (5, "reject")  # still inside the speech window
    assert last(chain(cfg, k=ticker(cfg, adv_cr=40.0))) == (6, "reject")
    assert last(chain(cfg, k=ticker(cfg, in_ban=True))) == (7, "reject")
    assert last(chain(cfg, k=ticker(cfg, band=(900.0, 1010.0)))) == (7, "reject")  # 0.8% from the upper band
    assert last(chain(cfg, k=ticker(cfg, tech=tech(rsi=80.0)))) == (8, "reject")
    assert last(chain(cfg, k=ticker(cfg, tech=tech(ema9=996.0)))) == (8, "reject")
    assert last(chain(cfg, k=ticker(cfg, tech=tech(oi_state="short_buildup")))) == (9, "reject")
    assert last(chain(cfg, market(bias_label="bearish"), ticker(cfg, score=0.5))) == (10, "reject")
    assert last(chain(cfg, k=ticker(cfg, tech=tech(atr=12.0, swing_low=None)))) == (11, "reject")  # SL 1.8%


def test_modifiers_and_overrides(cfg):
    res = chain(cfg, market(nifty_adx5=12.0, first_hour_range_pct=0.2))
    assert res[3].action == "modify" and len(res) == 11
    assert chain(cfg, market(bias_label="bearish"))[9].action == "modify"  # |Score| 0.7 >= 0.65
    off = cfg.vetoes.model_copy(update={"disabled": [9]})
    res = chain(cfg, k=ticker(cfg, tech=tech(oi_state="short_buildup")), vc=off)
    assert res[8].action == "off" and len(res) == 11
    with pytest.raises(ValueError, match="cannot be switched off"):
        VetoConfig(disabled=[3])


# -- conviction and selection -------------------------------------------------------------------------------


def test_conviction_rules():
    sc = StrategyConfig()
    kw = dict(bias_label="bullish", direction=1, clean=True, late=False, bias_conflict=False)
    assert conviction_for(0.7, sc, grade="A", **kw) == "High"
    assert conviction_for(0.7, sc, grade="B", **kw) == "Medium"  # grade B caps at Medium
    assert conviction_for(0.7, sc, grade="A", **(kw | {"bias_label": "neutral"})) == "Medium"
    assert conviction_for(0.5, sc, grade="A", **kw) == "Medium"
    assert conviction_for(0.35, sc, grade="A", **kw) == "Low"
    assert conviction_for(0.7, sc, grade="A", **(kw | {"late": True})) == "Low"
    assert conviction_for(0.7, sc, grade="A", **(kw | {"clean": False})) == "Medium"
    # LLM down or no geo-risk flag (HLD §11): High capped at Medium, lower ones unchanged
    assert conviction_for(0.7, sc, grade="A", llm_cap=True, **kw) == "Medium"
    assert conviction_for(0.35, sc, grade="A", llm_cap=True, **kw) == "Low"


def test_llm_cap_turns_a_high_card_medium(cfg):
    sc = cfg.strategy
    high = decide([inp("AAA", 0.95, t=0.9)], market(), DayState(), sc, cfg.vetoes, IST)[0]
    assert high.status == "card" and high.conviction == "High"
    down = market(conviction_cap="LLM down: extract_event timeout at 10:20")
    capped = decide([inp("AAA", 0.95, t=0.9)], down, DayState(), sc, cfg.vetoes, IST)[0]
    assert capped.status == "card" and capped.conviction == "Medium"


def inp(sym, s, t=0.6, grade="A", **kw) -> TickerInput:
    return TickerInput(sym, s, contrib(grade), tech(symbol=sym, score=TechScore(t, {}), **kw), adv_cr=500.0)


def test_decide_ranks_selects_and_limits(cfg):
    sc, vc = cfg.strategy.model_copy(update={"card_limit": "per_side"}), cfg.vetoes
    inputs = [
        inp("AAA", 0.50),
        inp("BBB", 0.80),
        inp("CCC", 0.20),
        inp("DDD", 0.60, t=0.1),
        inp("EEE", 0.9, grade="C"),
        TickerInput("FFF", 0.7, contrib(), None),
    ]
    out = {d.symbol: d for d in decide(inputs, market(), DayState(), sc, vc, IST)}
    assert out["BBB"].status == "card" and out["BBB"].rank == 1 and out["BBB"].conviction == "High"
    assert out["BBB"].score == pytest.approx(0.6 * 0.8 + 0.4 * 0.6)
    # past the per-side limit: still a card, for the record only
    assert out["AAA"].status == "card" and out["AAA"].record_only == "card_limit"
    assert "record only: daily limit" in out["AAA"].reason and out["BBB"].record_only is None
    assert "|S| 0.20" in out["CCC"].reason
    assert "does not confirm" in out["DDD"].reason
    assert out["EEE"].reason == "evidence grade C"
    assert out["FFF"].status == "no_technicals"
    assert "price above VWAP" in why_template(out["BBB"]) and "S +0.80" in why_template(out["BBB"])


def test_taken_limit_issues_every_card_until_trades_are_taken(cfg):
    sc = cfg.strategy.model_copy(update={"card_limit": "taken", "max_taken": 2})
    inputs = [inp("AAA", 0.50), inp("BBB", 0.80), inp("CCC", 0.70)]
    day = DayState()
    out = {d.symbol: d for d in decide(inputs, market(), day, sc, cfg.vetoes, IST)}
    assert {s for s, d in out.items() if d.status == "card"} == {"AAA", "BBB", "CCC"}  # no per-side cap
    assert day.cards == {1: 3}
    done = DayState(taken=2)
    d = decide([inp("DDD", 0.9)], market(), done, sc, cfg.vetoes, IST)[0]
    assert d.status == "card" and d.record_only == "trade_limit"
    assert d.reason == "record only: daily limit, 2 of 2 trades taken" and done.cards == {}  # counts nothing
    one = decide([inp("DDD", 0.9)], market(), DayState(taken=1), sc, cfg.vetoes, IST)[0]
    assert one.status == "card" and one.record_only is None


def test_capital_pool_sizes_on_what_open_trades_leave(cfg):
    sc = cfg.strategy.model_copy(update={"capital_pool": True, "pool_leverage": 1.0, "capital": 500_000})
    d = decide([inp("AAA", 0.8)], market(), DayState(deployed=200_000), sc, cfg.vetoes, IST)[0]
    assert d.status == "card" and d.size.free == 300_000
    assert d.size.qty * d.plan.entry_high <= 300_000
    full = decide([inp("BBB", 0.8)], market(), DayState(deployed=499_990), sc, cfg.vetoes, IST)[0]
    # no capital free: a card for the record only, sized as if the pool were free
    assert full.status == "card" and full.record_only == "capital" and full.size.qty > 1
    assert full.reason == "record only: ₹499,990 of ₹500,000 in open trades" and full.size.free is None
    off = decide([inp("CCC", 0.8)], market(), DayState(deployed=499_990),
                 sc.model_copy(update={"capital_pool": False}), cfg.vetoes, IST)[0]  # fmt: skip
    assert off.status == "card" and off.size.free is None


def test_vetoed_leader_lets_the_next_one_through(cfg):
    inputs = [inp("BBB", 0.80, rsi=80.0), inp("AAA", 0.50)]
    day = DayState()
    out = {d.symbol: d for d in decide(inputs, market(), day, cfg.strategy, cfg.vetoes, IST)}
    assert out["BBB"].status == "vetoed" and out["BBB"].reason.startswith("veto 8 divergence")
    assert out["AAA"].status == "card" and out["AAA"].rank == 2 and out["AAA"].conviction == "Medium"
    assert day.cards == {1: 1} and day.carded == {"AAA"}
    again = decide([inp("AAA", 0.9)], market(), day, cfg.strategy, cfg.vetoes, IST)
    assert again[0].reason == "already has a card today"


def test_late_halves_s_unless_technicals_confirm_and_short_side(cfg):
    from app.reaction.features import Reaction

    late = Reaction("AAA", 1, T, T, "confirming", True, True)
    # late, but T +0.60 confirms the news: S kept whole and the conviction as if not late
    x = replace(inp("AAA", 0.8), reaction=late)
    d = decide([x], market(), DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    on_time = decide([inp("AAA", 0.8)], market(), DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    assert d.s == 0.8 and d.late and d.t_confirms and d.status == "card"
    assert d.conviction == on_time.conviction != "Low"
    # late and T does not confirm: halved (and stopped by T anyway)
    weak = replace(inp("AAA", 0.8, t=0.1), reaction=late)
    d = decide([weak], market(), DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    assert d.s == 0.4 and d.late and d.status != "card"
    # S 0.5 late: halved it would miss s_min 0.30; confirmed it stays a candidate at 0.5
    weak = replace(inp("AAA", 0.5, t=0.0), reaction=late)
    d = decide([weak], market(), DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    assert d.s == 0.25 and d.reason.endswith("(halved: late)")
    d = decide(
        [replace(inp("AAA", 0.5), reaction=late)], market(), DayState(), cfg.strategy, cfg.vetoes, IST
    )[0]
    assert d.s == 0.5 and "|S|" not in d.reason
    short = TickerInput(
        "SSS",
        -0.8,
        contrib(),
        tech(
            symbol="SSS",
            price=994.0,
            ema9=995.0,
            ema21=998.0,
            vwap=997.0,
            rsi=40.0,
            oi_state="short_buildup",
            swing_high=1003.0,
            levels=daily_levels(1020.0, 970.0, 1000.0),  # S1 973.33 leaves room past TP1 983
            score=TechScore(-0.6, {}),
        ),
        adv_cr=500.0,
    )
    d = decide([short], market(bias_label="bearish"), DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    assert d.status == "card" and d.direction == -1 and d.conviction == "High"


def test_directionless_day_keeps_high_only(cfg):
    calm = market(nifty_adx5=12.0, first_hour_range_pct=0.2)
    d = decide([inp("AAA", 0.5)], calm, DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    assert d.status == "vetoed" and "only High" in d.reason
    d = decide([inp("BBB", 0.9)], calm, DayState(), cfg.strategy, cfg.vetoes, IST)[0]
    # 4 modified the chain, so the vetoes are not clean: High is not reached either
    assert d.status == "vetoed"


def test_no_card_when_the_newest_candle_is_stale(cfg):
    """A stock whose candles stopped (a feed gap, a halt, or outside the Fyers backup during a Kite
    outage) gets no card from old prices."""
    sc = cfg.strategy
    fresh = inp("AAA", 0.8)  # bar 10:25-10:30, run at 10:30
    stale = inp("BBB", 0.8, bar_ts=T - timedelta(minutes=20))  # closed 10:15: 15 minutes old
    out = {d.symbol: d for d in decide([fresh, stale], market(), DayState(), sc, cfg.vetoes, IST,
                                       max_bar_age_s=600)}  # fmt: skip
    assert out["AAA"].status == "card"
    assert out["BBB"].status == "no_technicals" and "since 10:15" in out["BBB"].reason
    # Off (replays of old configs, other callers): the candle's age is not checked.
    assert decide([stale], market(), DayState(), sc, cfg.vetoes, IST)[0].status == "card"


def test_event_windows_bounds_and_alert(cfg):
    from app.delivery import alerts
    from app.strategy.vetoes import v5_event

    ev = EventWindow(at=T + timedelta(minutes=45), until=T + timedelta(minutes=60), label="RBI")
    vc = cfg.vetoes.model_copy(update={"event_windows": [ev], "event_window_min": 30})
    k = ticker(cfg)
    assert v5_event(market(t=T), k, vc, cfg.strategy, None).action == "pass"  # 45 min before
    assert v5_event(market(t=T + timedelta(minutes=16)), k, vc, cfg.strategy, None).action == "reject"
    assert v5_event(market(t=T + timedelta(minutes=89)), k, vc, cfg.strategy, None).action == "reject"
    assert v5_event(market(t=T + timedelta(minutes=91)), k, vc, cfg.strategy, None).action == "pass"
    assert alerts.event_calendar_problems([ev], T, 75) == {}
    assert list(alerts.event_calendar_problems([ev], T + timedelta(days=1), 75)) == ["vetoes:events"]
    assert list(alerts.event_calendar_problems([ev], T - timedelta(days=80), 75)) == ["vetoes:events"]
    with pytest.raises(ValueError, match="time zone"):
        EventWindow(at=datetime(2027, 2, 5, 10, 0), label="naive")  # noqa: DTZ001
    shipped = cfg.vetoes.event_windows  # the yaml's calendar: aware times, in order
    assert shipped and [e.at for e in shipped] == sorted(e.at for e in shipped)


def test_pre_cutoff_rule_and_config(cfg):
    from datetime import date

    from app.core.config import LlmConfig, LlmTaskConfig
    from app.metrics.service import pit_key
    from app.research.engine import is_pre_cutoff

    cut = {"m": date(2026, 6, 30)}
    assert is_pre_cutoff(cut, "m", datetime(2026, 6, 30, 12, 0, tzinfo=IST))
    assert not is_pre_cutoff(cut, "m", datetime(2026, 7, 1, 4, 0, tzinfo=IST))
    assert is_pre_cutoff(cut, "fallback-model", datetime(2026, 12, 1, tzinfo=IST))  # unknown: assume it knows
    model = cfg.llm.tasks["extract_event"].model
    assert model in cfg.llm.training_cutoff
    with pytest.raises(ValueError, match="training_cutoff has no date"):
        LlmConfig(tasks={"extract_event": LlmTaskConfig(model="x")})
    assert LlmConfig(enabled=False, tasks={"extract_event": LlmTaskConfig(model="x")})  # off: not needed
    assert (
        pit_key([]) == "clean"
        and pit_key(["pre_cutoff", "backfill_assumed"]) == "pre_cutoff + backfill_assumed"
    )


# -- zone cap and a new card after one with no entry ------------------------------------------------------


def test_wide_pullback_zone_is_capped_so_the_stop_stays_below_it(cfg):
    """ZYDUSLIFE 17 Dec 10:57: VWAP 1262.0, EMA9 1272.7, ATR ~5.33: the stop (1264.7) fell inside the
    zone 1262-1272.7. The zone is now at most 0.5R deep: 1268.7-1272.7."""
    t = tech(price=1280.3, vwap=1262.0, ema9=1272.7, ema21=1268.0, atr=8 / 1.5, swing_low=1250.0,
             opening_range=(1290.0, 1255.0), levels=None)  # fmt: skip
    p = battle_plan(t, 1, 1280.3, T, cfg.strategy.plan, IST)
    assert p.setup == "pullback" and p.sl == 1264.7 and p.r == pytest.approx(8.0)
    assert (p.entry_low, p.entry_high) == (1268.7, 1272.7) and p.entry_low > p.sl
    off = battle_plan(t, 1, 1280.3, T, cfg.strategy.plan.model_copy(update={"max_zone_r": 0}), IST)
    assert (off.entry_low, off.entry_high) == (1262.0, 1272.7)  # the old zone, stop inside it
    # Short mirror: zone 1262-1272.7 below the price, worst fill 1262, stop 1270, zone 1262-1266
    s = tech(price=1255.0, vwap=1272.7, ema9=1262.0, ema21=1266.0, atr=8 / 1.5, swing_high=1290.0,
             opening_range=(1290.0, 1250.0), levels=None)  # fmt: skip
    p = battle_plan(s, -1, 1255.0, T, cfg.strategy.plan, IST)
    assert p.sl == 1270.0 and (p.entry_low, p.entry_high) == (1262.0, 1266.0) and p.entry_high < p.sl


def test_a_card_with_no_entry_lets_the_stock_get_another(cfg):
    sc = cfg.strategy
    # the first card expired with no entry: day_state leaves it out of carded but counts it
    day = DayState(per_symbol={"AAA": 1})
    d = decide([inp("AAA", 0.9)], market(), day, sc, cfg.vetoes, IST)[0]
    assert d.status == "card" and day.per_symbol == {"AAA": 2}
    again = decide([inp("AAA", 0.9)], market(), DayState(per_symbol={"AAA": 2}), sc, cfg.vetoes, IST)[0]
    assert again.status == "not_selected" and again.reason == "2 cards on this stock today (max)"


async def test_day_state_recard(monkeypatch):
    from types import SimpleNamespace as NS

    from app.strategy import pipeline

    at = datetime(2026, 12, 17, 11, 45, tzinfo=IST)
    cards = [
        NS(symbol="EXP", direction=1, status="expired", status_at=at - timedelta(minutes=3)),
        NS(symbol="MIS", direction=1, status="missed", status_at=at - timedelta(minutes=1)),
        NS(symbol="LIVE", direction=1, status="new", status_at=None),
        NS(symbol="LATER", direction=1, status="expired", status_at=at + timedelta(minutes=5)),  # replay
        NS(symbol="CAN", direction=-1, status="cancelled", status_at=at - timedelta(minutes=9)),
        NS(symbol="WON", direction=1, status="target", status_at=at - timedelta(minutes=9)),
        NS(symbol="REC", direction=-1, status="sl", status_at=at - timedelta(minutes=9),
           record_only="capital"),  # fmt: skip
    ]
    for c in cards:
        c.record_only = getattr(c, "record_only", None)

    async def cards_as_of(*a, **k):
        return cards

    async def zero(*a, **k):
        return 0

    monkeypatch.setattr(pipeline.repo, "cards_as_of", cards_as_of)
    monkeypatch.setattr(pipeline.repo, "taken_count", zero)
    monkeypatch.setattr(pipeline.repo, "deployed_value", zero)
    st = await pipeline.day_state(None, at.date(), at)
    assert st.carded == {"LIVE", "LATER", "CAN", "WON", "REC"}  # expired / missed by now: free for a new card
    assert st.per_symbol["EXP"] == 1 and st.cards == {1: 5, -1: 1}
    assert st.stops == 0 and "REC" not in st.stopped  # a record-only stop is no trade's loss
    old = await pipeline.day_state(None, at.date(), at, recard=False)
    assert old.carded == {c.symbol for c in cards}
