"""End-of-day card debrief (History page): the recorded card, its candles and its shadow pricing."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

from app.core.clock import IST
from app.delivery.debrief import build, day_after
from app.delivery.tracker import Levels
from app.quant.service import TrendPoint

DAY = date(2026, 12, 21)


def at(h: int, m: int) -> datetime:
    return datetime(2026, 12, 21, h, m, tzinfo=IST)


CLOSE = at(15, 30)


def bar(t: datetime, h: float, lo: float, c: float):
    return NS(ts=t, o=c, h=h, l=lo, c=c)


def card(**kw):
    """A Short like MAHABANK on 21 Dec: zone 90.08 - 90.53, stop 90.99, TP1 88.26."""
    base = dict(
        id=1, candidate_id=1, trading_day=DAY, symbol="TESTBANK", direction=-1, setup="pullback",
        entry_low=90.08, entry_high=90.53, sl=90.99, targets=[88.26, 87.8], r=0.91, qty=2775,
        risk_amount=2525.0, risk_pct=0.75, qty_capped_by="pool_share", conviction="Medium",
        evidence_grade="B",
        s=-0.93, t=-0.28, score=-0.67, late=True, bias_label="neutral", regime="trending",
        reaction_state="priced_in", why="Fraud at the bank; gapped down below VWAP.", status="expired",
        cancel_reason=None, approved_at=at(10, 20), entry_from=at(10, 25), valid_until=at(11, 5),
        force_exit_at=at(15, 15), tradable_from=None, triggered_at=None, closed_at=at(11, 5),
        theoretical_r=0.0, status_at=at(11, 5), record_only=None,
    )  # fmt: skip
    return NS(**(base | kw))


def cand(variants=None):
    shadow = {"entry": {"run": True, "variants": variants}} if variants else {}
    return NS(plan=None, technicals={"rvol": 2.0, "atr": 0.605}, veto_results=[], shadow=shadow)


FALL = [bar(at(10, 25) + timedelta(minutes=i), 90.0 - i * 0.05, 89.9 - i * 0.05, 89.95 - i * 0.05)
        for i in range(60)]  # fmt: skip


def test_day_after_measures_the_move_in_r_and_the_nearest_approach():
    lv = Levels(-1, 90.08, 90.53, 90.99, (88.26, 87.8), at(11, 5), at(15, 15), None, at(10, 25))
    d = day_after(lv, FALL, at(10, 25), CLOSE)
    assert d is not None and d["high"] == 90.0 and d["close"] == FALL[-1].c
    assert round(d["best_r"], 2) == round((90.08 - FALL[-1].l) / lv.r, 2)
    assert d["adverse_r"] == 0.0  # never traded above the worst fill
    assert round(d["nearest"], 2) == 0.08  # 90.08 - the 90.00 high: never reached the zone
    assert d["tp1_at"] is not None and d["tp1_at"] < CLOSE
    assert day_after(lv, [], at(10, 25), CLOSE) is None


def test_no_entry_on_a_big_move_says_the_idea_was_right():
    variants = {"follow+guard+confirm": ["expired", 0.0, 0, 90.08, 0.91],
                "market": ["trail_stop", 2.1, 3, 89.9, 0.91]}  # fmt: skip
    d = build(card(), cand(variants), [(at(11, 5), "expired", 90.08)], None, None, FALL, CLOSE,
              "follow+guard+confirm")  # fmt: skip
    assert d.available and d.headline == "TESTBANK Short: expired without an entry"
    titles = [s["title"] for s in d.sections]
    assert titles[:4] == ["Why it was issued", "The plan", "What happened", "The rest of the day"]
    assert any("Warning signs: late" in x for x in d.sections[0]["items"])
    assert any("size set by its share of the pool" in x for x in d.sections[1]["items"])
    assert any("0.08 away" in x for x in d.sections[2]["items"])
    modes = next(s for s in d.sections if s["title"].startswith("Other entry modes"))["items"]
    assert modes[0].endswith(": market") and "follow+guard+confirm (live)" in modes[1]
    assert d.takeaways[0].startswith("The idea was right: the price moved")
    assert "market would have made +2.10R, against no trade for the live mode" in d.takeaways[1]


def test_guard_cancel_names_the_candle_and_the_line():
    c = card(status="cancelled", cancel_reason="trend_guard", closed_at=at(10, 25), status_at=at(10, 25))
    point = TrendPoint(at(10, 25), 90.22, 90.4, 91.19, 90.09)
    d = build(c, cand(), [(at(10, 25), "cancelled", 90.08)], None, None, FALL, CLOSE, "follow+guard+confirm",
              point)  # fmt: skip
    assert "the trend guard cancelled it while it waited" in d.headline
    assert any("10:25 candle closed at 90.22, 0.13 above VWAP (90.09)" in x for x in d.sections[2]["items"])
    assert "because the trend guard cancelled it" in d.takeaways[0]


def test_a_stopped_card_reports_its_fill_and_the_warning_signs():
    c = card(direction=1, entry_low=2170.55, entry_high=2173.05, sl=2163.25, targets=[2192.65], qty=230,
             status="sl", triggered_at=at(10, 17), closed_at=at(10, 26), theoretical_r=-1.0,
             qty_capped_by="capital")  # fmt: skip
    j = NS(entry_fill=2173.05, entry_qty=230, exit_fill=2163.25, source="paper")
    bars = [bar(at(10, 17), 2174, 2170, 2172), bar(at(10, 26), 2166, 2163, 2163.5)]
    d = build(c, cand(), [(at(10, 17), "triggered", 2173.05), (at(10, 26), "sl", 2163.25)], j, None, bars,
              CLOSE, "follow+guard+confirm")  # fmt: skip
    happened = d.sections[2]["items"]
    assert happened[:2] == ["10:17 entered at 2,173.05", "10:26 stopped out at 2,163.25"]
    assert "Your fills (paper): 230 in at 2,173.05, out at 2,163.25: −₹2,254 before charges." in happened
    assert d.takeaways[:2] == [
        "Stopped out 9 min after the entry.",
        "The warning signs were there: the move was late or rated priced in.",
    ]  # fmt: skip


def test_a_record_only_card_says_it_was_never_a_trade():
    c = card(status="force_exit", triggered_at=at(10, 30), closed_at=at(15, 15), theoretical_r=1.6,
             record_only="trade_limit")  # fmt: skip
    d = build(c, cand(), [(at(10, 30), "triggered", 90.08), (at(15, 15), "force_exit", 87.6)], None, None,
              FALL, CLOSE, "follow+guard+confirm")  # fmt: skip
    assert d.headline.startswith("TESTBANK Short (record only): ")
    assert d.sections[2]["items"][0].startswith("Record only: the day's trades were already taken")
    assert d.takeaways[0] == (
        "Not a trade (the day's trades were already taken); as a trade it would have made +1.60R."
    )
