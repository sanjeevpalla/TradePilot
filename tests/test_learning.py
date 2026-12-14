"""Card reviews (HLD §10.3): facts, the rule-based first guess and the grounded LLM draft, pure."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from app.core.config import ReviewConfig
from app.learning.reviews import CardInfo, Fill, facts, kind_of, measure, suggest
from app.llm.client import LlmResult
from app.llm.tasks import draft_card_review
from tests.test_reaction import IST, B

T0 = datetime(2026, 12, 14, 10, 30, tzinfo=IST)
RC = ReviewConfig()
PUB = T0 - timedelta(minutes=10)


def info(**kw) -> CardInfo:
    base = dict(
        symbol="ABC", direction=1, setup="pullback", entry_low=99.0, entry_high=100.0, sl=98.0, r=2.0,
        targets=(104.0, 105.0), targets_hit=0, status="sl", theoretical_r=-1.0, approved_at=T0,
        triggered_at=T0 + timedelta(minutes=2), closed_at=T0 + timedelta(minutes=12),
        s=0.5, t=0.3, score=0.42,
        evidence_grade="A", late=False, bias_label="bullish", regime="trending",
        reaction={"state": "confirming", "move_atr": 0.4, "abnormal_nifty_atr": 0.3,
                  "published_at": PUB.isoformat()},
        headline="ABC wins order",
    )  # fmt: skip
    return CardInfo(**(base | kw))


def path(*hl: tuple[float, float], start: datetime | None = None) -> list[B]:
    s = start or T0 + timedelta(minutes=2)
    return [
        B(s + timedelta(minutes=i), (lo + hi) / 2, hi, lo, (lo + hi) / 2, 100)
        for i, (lo, hi) in enumerate(hl)
    ]


FLAT_NIFTY = path(*[(24000.0, 24010.0)] * 10)


def test_measure_excursions_timing_and_execution():
    c = info()
    m = measure(c, path((99.5, 100.8), (98.9, 100.2), (97.9, 99.0)), FLAT_NIFTY, Fill(True, 100.6, -1.4))
    assert round(m["mfe_r"], 2) == 0.4 and round(m["mae_r"], 2) == -1.05
    assert m["news_to_card_min"] == 10 and m["card_to_entry_min"] == 2 and m["in_trade_min"] == 10
    assert round(m["slippage_r"], 2) == 0.3 and m["actual_r"] == -1.4
    f = facts(c, m, IST)
    assert f["best_move_r"] == "+0.40" and f["news_at"] == "10:20" and f["entry_slippage_r"] == "+0.30"
    assert f["targets_hit"] == "0 of 2" and f["trader_took_it"] == "yes"


def test_suggest_order_of_causes():
    c = info()
    never = path((99.5, 100.3), (97.9, 99.5))  # best move 0.15R: the news was read wrong
    assert suggest(c, measure(c, never, FLAT_NIFTY, None), RC) == "sentiment_wrong"
    worked = path((99.5, 102.5), (97.9, 101.0))  # 1.25R in favour, then the stop
    assert suggest(c, measure(c, worked, FLAT_NIFTY, None), RC) == "technical_failure"
    middling = path((99.5, 101.0), (97.9, 100.0))
    assert suggest(c, measure(c, middling, FLAT_NIFTY, None), RC) == "normal_variance"
    falling = path((24000.0, 24010.0), *[(23800.0, 23850.0)] * 9)  # Nifty -0.8% during the trade
    assert suggest(c, measure(c, middling, falling, None), RC) == "macro_shock"
    assert suggest(c, measure(c, middling, FLAT_NIFTY, Fill(True, 101.5, -1.8)), RC) == "execution"
    assert suggest(replace(c, late=True), measure(c, middling, FLAT_NIFTY, None), RC) == "priced_in"
    slow = replace(
        c, reaction=c.reaction | {"move_atr": 1.5, "published_at": (T0 - timedelta(minutes=40)).isoformat()}
    )
    assert suggest(slow, measure(slow, middling, FLAT_NIFTY, None), RC) == "too_slow"


def test_win_review_is_light():
    c = info(status="target", theoretical_r=2.25, targets_hit=2)
    assert kind_of(c.theoretical_r) == "win" and kind_of(-0.1) == "loss"
    up = path((24000.0, 24010.0), *[(24150.0, 24200.0)] * 9)  # Nifty +0.8% with a long
    assert suggest(c, measure(c, path((99.5, 105.1)), up, None), RC) == "market_drift"
    assert suggest(c, measure(c, path((99.5, 105.1)), FLAT_NIFTY, None), RC) == "as_stated"


class FakeLlm:
    def __init__(self, out: dict | None, status: str = "ok"):
        self.out, self.status, self.seen = out, status, None

    async def run(self, task, payload, user_text, schema, model_cls):
        self.seen = (task, payload)
        return LlmResult(self.status, self.out, "m", "v1")


async def test_draft_is_grounded_against_the_facts():
    c = info()
    f = facts(c, measure(c, path((99.5, 100.8), (97.9, 99.0)), FLAT_NIFTY, None), IST)
    good = FakeLlm({"cause": "sentiment_wrong", "reason": "Best move only +0.40R before the stop at 10:32."})
    res, cause, reason, ok = await draft_card_review(good, f, "sentiment_wrong")  # type: ignore[arg-type]
    assert (
        ok and cause == "sentiment_wrong" and reason and good.seen[1]["rule_suggestion"] == "sentiment_wrong"
    )
    bad = FakeLlm({"cause": "technical_failure", "reason": "It rallied 2.5R first."})
    _, cause, _, ok = await draft_card_review(bad, f, "sentiment_wrong")  # type: ignore[arg-type]
    assert cause == "technical_failure" and not ok  # cause kept, reason shown as unchecked
    _, cause, reason, ok = await draft_card_review(FakeLlm(None, "off"), f, "x")  # type: ignore[arg-type]
    assert cause is None and reason is None and not ok


# -- champion and challenger (M9b) ---------------------------------------------------------------------------

import pytest  # noqa: E402

from app.core.config import ChallengerConfig, RefitConfig, StrategyConfig, load_config  # noqa: E402
from app.learning import overrides as ov  # noqa: E402
from app.learning.challenger import judge  # noqa: E402
from app.learning.refit import walk_forward  # noqa: E402
from app.metrics.baselines import Cand  # noqa: E402
from app.metrics.costs import CostsConfig  # noqa: E402
from tests.conftest import ROOT  # noqa: E402


def test_overrides_are_whitelisted_bounded_and_versioned():
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    cfg = loaded.config
    new = ov.apply(cfg, {"strategy.s_weight": 0.7, "strategy.plan.valid_min": 30.0})
    assert new.strategy.s_weight == 0.7 and new.strategy.t_weight == pytest.approx(0.3)
    assert new.strategy.plan.valid_min == 30 and isinstance(new.strategy.plan.valid_min, int)
    assert cfg.strategy.s_weight == 0.6  # the base is untouched
    with pytest.raises(ValueError, match="not learnable"):
        ov.validate({"strategy.risk_pct": 2})
    # the trader's RRR decision is a setting (Settings page), never learned: proposals refuse it
    assert ov.validate({"strategy.plan.tp1_r": 1.0}) == {"strategy.plan.tp1_r": 1.0}
    assert "strategy.plan.tp1_r" not in ov.LEARNABLE
    with pytest.raises(ValueError, match="between"):
        ov.validate({"strategy.s_min": 0.9})
    with pytest.raises(ValueError, match="below"):
        ov.apply(cfg, {"strategy.medium_at": 0.7, "strategy.high_at": 0.6})
    v = ov.effective_version(loaded.version, {"strategy.s_min": 0.35})
    assert v != loaded.version and v == ov.effective_version(loaded.version, {"strategy.s_min": 0.35000001})
    assert ov.effective_version(loaded.version, {}) == loaded.version
    assert "strategy.s_min: 0.35" in ov.effective_text(loaded.text, {"strategy.s_min": 0.35})


def test_promotion_rules():
    cc = ChallengerConfig()
    champ = {"trades": 40, "expectancy": 0.10, "max_drawdown": 5.0}
    ok, delta, _ = judge(champ, {"trades": 40, "expectancy": 0.16, "max_drawdown": 4.0}, cc)
    assert ok and delta == pytest.approx(0.06)
    ok, _, why = judge(champ, {"trades": 40, "expectancy": 0.13, "max_drawdown": 4.0}, cc)
    assert not ok and any("needs 0.05R" in r for r in why)
    ok, _, why = judge(champ, {"trades": 40, "expectancy": 0.30, "max_drawdown": 6.0}, cc)
    assert not ok and any("deeper" in r for r in why)
    ok, _, why = judge(champ, {"trades": 12, "expectancy": 0.30, "max_drawdown": 1.0}, cc)
    assert not ok and any("needs 30" in r for r in why)


def _cands(months: int) -> list[Cand]:
    """Each day one run with two stocks: A (strong S, weak T) loses, B (weaker S, strong T) wins."""
    plan = {"entry_low": 99.0, "entry_high": 100.0, "r": 2.0, "sl": 98.0, "targets": [104.0, 105.0]}
    out, d = [], date(2026, 1, 1)
    while d < date(2026, 1 + months, 1):  # months < 12
        if d.weekday() < 5:
            ts = datetime(d.year, d.month, d.day, 4, 30, tzinfo=IST)
            out.append(
                Cand(ts, d, f"A{d}", 0.8, 0.25, None, "A", None, None, None, {1: plan}, {1: ("sl", -1.0, 1)})
            )
            out.append(Cand(ts, d, f"B{d}", 0.5, 0.45, None, "A", None, None, None, {1: plan},
                            {1: ("target", 2.25, 2)}))  # fmt: skip
        d += timedelta(days=1)
    return out


def test_walk_forward_finds_the_better_minimum_out_of_sample():
    rc, sc = RefitConfig(), StrategyConfig()
    report = walk_forward(_cands(6), rc, CostsConfig(), sc, 0.05)
    assert len(report["folds"]) == 2 and report["out_of_sample"]["champion"]["expectancy"] < 0
    assert report["delta_r"] > 2 and report["test_month"] == "2026-06"
    # only the T minimum changes: weights and S minimum stay the champion's (closest set that wins)
    assert report["proposal"] == {"strategy.s_weight": 0.6, "strategy.s_min": 0.3, "strategy.t_min": 0.3}
    short = walk_forward(_cands(4), rc, CostsConfig(), sc, 0.05)
    assert short["proposal"] is None and "needs 5 months" in short["reason"]
