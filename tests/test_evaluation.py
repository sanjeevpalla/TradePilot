"""Evaluation set, calibration fallback and the alpha-decay study (HLD §10.0, §10.2, §5.3.1), pure."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.core.config import EvidenceConfig, load_config
from app.evaluation.alpha_decay import Event, aggregate, measure, p75, price_at, too_fast
from app.evaluation.metrics import Item, calibration, evaluate
from app.reaction.features import Reaction
from app.research.evidence import CalibrationTable, EvidenceInput, direction_accuracy
from app.strategy.engine import DayState, decide
from tests.conftest import ROOT
from tests.test_reaction import IST, B
from tests.test_strategy import T, inp, market

TARGETS = {"direction": 0.75, "event_type": 0.8, "entity": 0.95}


def it(label=1, pred=1, et="results", pet="results", tier="exchange", origin="rule", agree="yes", sym="ABC",
       true="ABC", llm=None, fb=None) -> Item:  # fmt: skip
    return Item(label, et, true, sym, pred, llm, fb, pet, tier, origin, agree)


def test_accuracy_excludes_neutral_labels_and_counts_neutral_predictions_wrong():
    items = [it(1, 1), it(-1, -1), it(1, 0), it(0, 1), it(1, 1, pet="mna"), it(1, 1, true=None)]
    r = evaluate(items, TARGETS)
    d = r["metrics"]["direction"]
    assert d["n"] == 5 and d["accuracy"] == pytest.approx(4 / 5) and d["passed"] is True
    assert r["metrics"]["event_type"]["accuracy"] == pytest.approx(5 / 6, abs=1e-3)
    assert (
        r["metrics"]["entity"]["accuracy"] == pytest.approx(5 / 6, abs=1e-3)
        and r["metrics"]["entity"]["passed"] is False
    )
    assert r["direction_confusion"]["+1->+0"] == 1
    assert it(1, 0).disagrees() and not it(1, 1).disagrees() and it(1, 1, true="XYZ").disagrees()


def test_calibration_cells_and_fallback():
    items = [it(1, 1)] * 30 + [it(1, -1, tier="media", origin="llm", agree="no")] * 10
    rows = {(r["source_tier"], r["event_type_origin"], r["model_agreement"]): r for r in calibration(items)}
    assert rows[("exchange", "rule", "yes")]["direction_acc"] == 1.0
    assert rows[("media", "*", "*")]["n_direction"] == 10 and rows[("*", "*", "*")]["n_direction"] == 40
    table = CalibrationTable(30, {k: (r["n_direction"], r["direction_acc"]) for k, r in rows.items()})
    assert table.lookup("exchange", "rule", "yes") == (1.0, "exchange/rule/yes")
    assert table.lookup("media", "llm", "no") == (0.75, "*/*/*")  # 10 items: falls back to overall 30/40
    cfg = EvidenceConfig()
    e = EvidenceInput("media", "alias", True, False, 0, False, "llm")
    assert direction_accuracy(cfg, e) == pytest.approx(0.75 - cfg.disagreement_penalty)  # provisional
    assert direction_accuracy(cfg, e, table) == 0.75
    assert direction_accuracy(cfg, e, CalibrationTable(30, {})) == direction_accuracy(cfg, e)


T0 = datetime(2026, 12, 14, 10, 0, tzinfo=IST)


def bars(*closes: float, start: datetime = T0 - timedelta(minutes=1)) -> list[B]:
    return [B(start + timedelta(minutes=i), c, c, c, c, 100) for i, c in enumerate(closes)]


def test_alpha_decay_measures_the_move_left():
    # the stock jumps 1% in the first 2 minutes, then drifts another 0.5% by the horizon; Nifty flat
    stock = bars(100, 100, 100.6, 101, 101, 101.2, 101.3, 101.4, 101.5, 101.5, 101.5, 101.5)
    nifty = bars(*[20000] * 12)
    assert price_at(stock, T0) == 100 and price_at(stock, T0 + timedelta(minutes=2)) == 100.6
    ev = Event("results", "exchange", "ABC", 1, T0)
    m = measure(ev, stock, nifty, [60, 120, 300], T0 + timedelta(minutes=10))
    assert m is not None and m[60][1] == pytest.approx(1.5)
    assert m[60][0] == pytest.approx((101.5 / 100 - 1) * 100) and m[120][0] == pytest.approx(
        (101.5 / 100.6 - 1) * 100
    )
    assert m[300][0] == pytest.approx((101.5 / 101.2 - 1) * 100)
    short = measure(replace(ev, direction=-1), stock, nifty, [60], T0 + timedelta(minutes=10))
    assert short[60][1] == pytest.approx(-1.5)
    rows = aggregate([(ev, m)] * 30, [60, 120, 300])
    at300 = next(r for r in rows if r["source_tier"] == "*" and r["entry_delay_s"] == 300)
    assert at300["share_of_move_left"] == pytest.approx(0.3 / 1.5, abs=0.01) and at300["n_events"] == 30
    flags = too_fast(rows, 240, 30, 0.5)  # p75 delay 240 s -> judged at 300 s
    assert [f["event_type"] for f in flags] == ["results"] and flags[0]["delay_s"] == 300
    assert too_fast(rows, 60, 30, 0.5) == [] and too_fast(rows, 240, 31, 0.5) == []
    assert p75([10, 20, 30, 40, 50]) == 40 and p75([]) is None


def test_excluded_event_type_and_configured_late_multiplier():
    cfg = load_config(ROOT / "config" / "tradepilot.yaml").config
    sc = cfg.strategy.model_copy(update={"excluded_event_types": ["order_win"]})
    d = decide([inp("AAA", 0.8)], market(), DayState(), sc, cfg.vetoes, IST)[0]
    assert d.status != "card" and "excluded" in d.reason
    late = Reaction("AAA", 1, T, T, "confirming", True, True)
    x = replace(inp("AAA", 0.8, t=0.1), reaction=late)  # T does not confirm the news: S is cut
    d = decide([x], market(), DayState(), cfg.strategy, cfg.vetoes, IST, late_s_multiplier=0.75)[0]
    assert d.s == pytest.approx(0.6)
