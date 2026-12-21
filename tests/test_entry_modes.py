"""Entry modes (strategy.entry): the zone over time, the trend guard, the confirmed fill, and their
comparison (app.metrics.entry)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from app.core.clock import IST
from app.core.config import EntryConfig
from app.delivery import entry_modes as em
from app.delivery.tracker import Levels, track
from app.metrics import entry as cmp
from app.quant.service import TrendPoint


def at(h: int, m: int) -> datetime:
    return datetime(2026, 12, 17, h, m, tzinfo=IST)


@dataclass(frozen=True)
class B:
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float


def bars(start: datetime, rows: list[tuple[float, float, float, float]]) -> list[B]:
    return [B(start + timedelta(minutes=i), *r) for i, r in enumerate(rows)]


# ZYDUSLIFE 17 Dec: a pullback card at 10:57, zone 1268.7-1272.7 (capped), SL 1264.7, R 8, targets 2R..4.5R
LV = Levels(1, 1268.7, 1272.7, 1264.7, (1288.7, 1292.7, 1296.7, 1300.7, 1304.7, 1308.7), at(11, 42),
            at(15, 15), None, at(11, 0))  # fmt: skip
# 11:00 the dip to 1273.2 (EMA9 1274.7 by then), then the run
RUN = bars(at(11, 0), [(1280, 1280.3, 1274.4, 1274.6), (1274.6, 1275.7, 1273.2, 1275.4)]
           + [(1276 + i, 1277.5 + i, 1275.8 + i, 1277 + i) for i in range(40)])  # fmt: skip
TREND = [TrendPoint(at(11, 0), 1279.9, 1274.1, 1268.0, 1266.5),
         TrendPoint(at(11, 5), 1277.2, 1274.7, 1269.0, 1267.6)]  # fmt: skip


def test_plain_fixed_is_the_tracker():
    tr, lv = em.run(LV, em.variant("fixed"), RUN, at(15, 31), setup="pullback", trend=TREND, atr=5.33,
                    tolerance_atr=0.1)  # fmt: skip
    ref = track(LV, RUN, at(15, 31))
    assert (tr.status, tr.r_multiple) == (ref.status, ref.r_multiple) == ("expired", 0.0) and lv == LV


def test_follow_moves_the_zone_with_ema9_and_catches_the_dip():
    v = em.variant("follow")
    segs, cancel = em.schedule(LV, v, setup="pullback", trend=TREND, atr=5.33, tolerance_atr=0.1)
    assert cancel is None and [s[0] for s in segs] == [None, at(11, 0), at(11, 5)]
    z = em.active(segs, at(11, 1))  # top = max(EMA9 1274.1, VWAP 1266.5) rounded up: 1274.1
    assert (z.entry_high, z.r) == (1274.1, pytest.approx(8.0)) and z.sl == pytest.approx(1266.1)
    assert z.targets[0] == pytest.approx(1290.1)  # 2R kept
    tr, filled = em.run(LV, v, RUN, at(15, 31), setup="pullback", trend=TREND, atr=5.33, tolerance_atr=0.1)
    assert tr.triggered_at == at(11, 1) and filled.entry_high == 1274.1 and tr.r_multiple > 0
    # a breakout zone does not follow
    segs, _ = em.schedule(LV, v, setup="breakout", trend=TREND, atr=5.33, tolerance_atr=0.1)
    assert len(segs) == 1


def test_market_fills_at_the_first_tradable_open_and_keeps_r():
    v = em.variant("market")
    tr, z = em.run(LV, v, RUN, at(15, 31), setup="pullback", trend=TREND, atr=5.33, tolerance_atr=0.1)
    assert tr.triggered_at == at(11, 0) and z.entry_high == 1280.0  # the 11:00 open, no wait for the zone
    assert (
        z.r == pytest.approx(LV.r) and z.sl == pytest.approx(1272.0) and z.targets[0] == pytest.approx(1296.0)
    )
    # the trader's delay: the first candle that starts at or after tradable_from
    late = replace(LV, tradable_from=at(11, 1) + timedelta(seconds=30))
    tr, z = em.run(late, v, RUN, at(15, 31), setup="pullback", trend=TREND, atr=5.33, tolerance_atr=0.1)
    assert tr.triggered_at == at(11, 2) and z.entry_high == RUN[2].o
    # no candle before the card's validity ends: expired, no trade
    tr, _ = em.run(LV, v, [], at(15, 31), setup="pullback", trend=TREND, atr=5.33, tolerance_atr=0.1)
    assert (tr.status, tr.r_multiple) == ("expired", 0.0)
    with pytest.raises(ValueError):
        EntryConfig.model_validate({"mode": "market"})  # never a live mode


def test_tolerance_raises_the_worst_fill_and_keeps_the_r_multiples():
    z = em.widen(LV, 0.55, 0.05)
    assert z.entry_high == 1273.25 and z.r == pytest.approx(8.55)
    assert z.targets[0] == pytest.approx(1273.25 + 2 * 8.55, abs=0.05)
    tr, _ = em.run(LV, em.variant("tolerance"), RUN, at(15, 31), setup="pullback", trend=TREND, atr=5.5,
                   tolerance_atr=0.1)  # fmt: skip
    assert tr.triggered_at == at(11, 1)  # the 1273.2 low is inside 1273.25


def test_guard_cancels_a_waiting_card_when_the_trend_breaks():
    broken = [TrendPoint(at(11, 0), 1266.0, 1270.0, 1268.0, 1267.0)]  # close below VWAP and EMA21
    v = em.variant("fixed+guard")
    tr, _ = em.run(LV, v, RUN, at(15, 31), setup="pullback", trend=broken, atr=5.33, tolerance_atr=0.1)
    assert tr.status == "cancelled" and tr.closed_at == at(11, 0) and tr.r_multiple == 0.0
    # after a fill the guard does nothing
    filled = bars(at(11, 0), [(1272, 1273, 1270, 1272)] + [(1272, 1273, 1271, 1272)] * 10)
    late = [TrendPoint(at(11, 5), 1266.0, 1270.0, 1268.0, 1267.0)]
    tr, _ = em.run(LV, v, filled, at(11, 12), setup="pullback", trend=late, atr=5.33, tolerance_atr=0.1)
    assert tr.status == "triggered"
    # short mirror: a close above VWAP breaks a Short
    assert em.broke(TrendPoint(at(11, 0), 101.0, 99.0, 100.0, 100.5), -1)
    assert not em.broke(TrendPoint(at(11, 0), 99.0, 99.5, 100.0, 100.5), -1)


def test_stricter_guards_ignore_a_close_just_past_vwap():
    """MAHABANK, 21 Dec: a Short's close 0.13 above a flat VWAP. guard cancels; guardb (0.15 ATR buffer) and
    guard2 (two closes in a row) do not; a clear break, or a second close past VWAP, still cancels."""
    t0 = at(11, 0)
    nudge = [TrendPoint(t0, 1266.0, 1270.0, 1265.0, 1266.1)]  # a Long: close just 0.1 below VWAP
    kw = dict(setup="pullback", atr=5.33, tolerance_atr=0.1, guard_buffer_atr=0.15)
    plain, _ = em.run(LV, em.variant("fixed+guard"), RUN, at(15, 31), trend=nudge, **kw)
    buffered, _ = em.run(LV, em.variant("fixed+guardb"), RUN, at(15, 31), trend=nudge, **kw)
    twice, _ = em.run(LV, em.variant("fixed+guard2"), RUN, at(15, 31), trend=nudge, **kw)
    assert plain.status == "cancelled" and buffered.status != "cancelled" and twice.status != "cancelled"
    clear = [TrendPoint(t0, 1263.0, 1270.0, 1265.0, 1266.1)]  # 2.9 below VWAP: beyond 0.15 x 5.33
    assert em.run(LV, em.variant("fixed+guardb"), RUN, at(15, 31), trend=clear, **kw)[0].status == "cancelled"
    two = nudge + [TrendPoint(t0 + timedelta(minutes=5), 1266.0, 1270.0, 1265.0, 1266.1)]
    tr, _ = em.run(LV, em.variant("fixed+guard2"), RUN, at(15, 31), trend=two, **kw)
    assert tr.status == "cancelled" and tr.closed_at == t0 + timedelta(minutes=5)
    back = [nudge[0], TrendPoint(t0 + timedelta(minutes=5), 1269.0, 1270.0, 1265.0, 1266.1), two[1]]
    assert em.run(LV, em.variant("fixed+guard2"), RUN, at(15, 31), trend=back, **kw)[0].status != "cancelled"
    assert em.variant("follow+guardb+confirm") == em.Variant("follow", "guardb", True)
    assert em.variant("follow+guard2+confirm").name == "follow+guard2+confirm"


def test_confirm_needs_a_close_at_or_above_the_zone_top():
    knife = bars(
        at(11, 0), [(1274, 1274, 1269, 1270), (1270, 1271, 1266, 1267)] + [(1267, 1268, 1263, 1264)] * 5
    )
    v = em.variant("fixed+confirm")
    tr, _ = em.run(LV, v, knife, at(11, 42), setup="pullback", trend=[], atr=5.33, tolerance_atr=0.1)
    assert tr.status == "expired"  # touched, never closed back above 1272.7: no fill, no stop-out
    plain = track(LV, knife, at(11, 42))
    assert plain.status == "sl"  # the fixed zone filled and was stopped
    held = bars(at(11, 0), [(1275, 1276, 1271, 1273)] + [(1273, 1274, 1272, 1273.5)] * 3)
    tr, _ = em.run(LV, v, held, at(11, 5), setup="pullback", trend=[], atr=5.33, tolerance_atr=0.1)
    assert tr.triggered_at == at(11, 0)


def test_missed_and_expiry_timing():
    from dataclasses import replace

    lv = replace(LV, tradable_from=at(11, 3))
    touch = bars(at(11, 0), [(1273, 1273, 1271, 1272)] + [(1280, 1281, 1279, 1280)] * 50)
    v = em.variant("fixed+guard")
    tr, _ = em.run(lv, v, touch, at(12, 0), setup="pullback", trend=[], atr=5.33, tolerance_atr=0.1)
    assert tr.status == "missed"
    tr, _ = em.run(lv, v, touch[:5], at(11, 10), setup="pullback", trend=[], atr=5.33, tolerance_atr=0.1)
    assert tr.status == "new"  # still waiting


def test_compare_counts_fills_runs_false_entries_and_r_per_plan(cfg):
    def cand(sym, card, run, variants):
        status = "card" if card else "vetoed"
        shadow = {"entry": {"run": run, "variants": variants}}
        return NS(trading_day=date(2026, 12, 17), symbol=sym, direction=1, status=status, shadow=shadow)

    caught = ["trail_stop", 3.0, 5, 101.0, 1.0]
    rows = [cmp.read(c) for c in [
        cand("A", True, True, {"fixed": ["expired", 0.0, 0, 100.0, 1.0], "follow": caught}),
        cand("B", True, False, {"fixed": ["sl", -1.0, 1, 100.0, 1.0], "follow": ["sl", -1.0, 1, 100.0, 1.0]}),
        cand("C", False, False, {"fixed": ["expired", 0.0, 0, 100.0, 1.0]}),
    ]]  # fmt: skip
    out = {
        v["name"]: v for v in cmp.compare(rows, ["fixed", "follow"], "fixed", cfg.metrics.costs, cfg.strategy)
    }
    f, w = out["fixed"], out["follow"]
    assert (f["plans"], f["fills"], f["runs"], f["caught"], f["false_entries"]) == (3, 1, 1, 0, 1) and f[
        "live"
    ]
    assert (w["plans"], w["fills"], w["caught"], w["false_entries"], w["capture"]) == (2, 2, 1, 1, 1.0)
    assert w["avg_r"] is not None and w["avg_r"] < 1.0  # after costs, below the gross (3 - 1) / 2
    assert w["r_per_plan"] == pytest.approx(w["total_r"] / 2, abs=1e-3)
    assert [p.symbol for p in cmp.setups(rows + rows)] == ["A", "B", "C"]
    assert cmp.read(NS(shadow={}, trading_day=None, symbol="X", direction=1, status="card")) is None


def test_entry_config_validates_variants(cfg):
    from pydantic import ValidationError

    from app.core.config import EntryConfig

    assert EntryConfig(mode="follow", trend_guard=True).live_variant == "follow+guard"
    with pytest.raises(ValidationError):
        EntryConfig(shadow=["chase"])
    with pytest.raises(ValidationError):
        EntryConfig(shadow=["follow+guard+guardb"])  # one guard at a time
    assert EntryConfig(shadow=["follow+guardb+confirm", "fixed+guard2"]).shadow[1] == "fixed+guard2"
    assert set(cfg.strategy.entry.shadow) >= {"fixed", "follow+guard"}


def test_trend_points_at_each_close_after_the_card(cfg):
    from app.quant import indicators as ind
    from app.quant.service import trend_points

    t0 = datetime(2026, 12, 16, 9, 15, tzinfo=IST)
    prev = [
        NS(ts=t0 + timedelta(minutes=5 * i), o=100, h=101, l=99, c=100 + i * 0.1, volume=1000)
        for i in range(30)
    ]
    t1 = datetime(2026, 12, 17, 9, 15, tzinfo=IST)
    today = [
        NS(ts=t1 + timedelta(minutes=5 * i), o=103, h=104 + i, l=102, c=103 + i, volume=500 + i)
        for i in range(6)
    ]
    pts = trend_points(prev + today, cfg, after=t1 + timedelta(minutes=12))
    assert [p.at for p in pts] == [
        t1 + timedelta(minutes=5 * k) for k in (15 // 5, 20 // 5, 25 // 5, 30 // 5)
    ]
    closes = [b.c for b in prev + today]
    assert pts[-1].ema9 == pytest.approx(float(ind.ema(closes, 9)[-1]))
    s = today  # VWAP over today's session only
    want = sum((b.h + b.l + b.c) / 3 * b.volume for b in s) / sum(b.volume for b in s)
    assert pts[-1].vwap == pytest.approx(want) and pts[-1].close == today[-1].c


# --- the one-year study (app.metrics.entry_study) ---


def _setup(day: int, d: int, setup: str, run: bool, variants: dict):
    from app.metrics.entry_study import Setup

    return Setup(date(2026, 12, day), "X", d, setup, at(10, 0), run, variants)


def test_study_v8_needs_vwap_ema_and_rsi_on_the_trade_side():
    from app.metrics.entry_study import _v8

    ok = NS(price=101, vwap=100, ema9=100.5, ema21=100.2, rsi=60)
    assert _v8(ok, 1, 75, 25) and not _v8(ok, -1, 75, 25)
    assert not _v8(NS(price=101, vwap=100, ema9=100.5, ema21=100.2, rsi=80), 1, 75, 25)  # stretched
    assert not _v8(NS(price=99, vwap=100, ema9=100.5, ema21=100.2, rsi=60), 1, 75, 25)  # below VWAP
    assert _v8(NS(price=99, vwap=100, ema9=99.5, ema21=99.8, rsi=40), -1, 75, 25)


def test_study_report_slices_and_dump(cfg, tmp_path):
    import json

    from app.metrics.entry_study import dump, report

    live = cfg.strategy.entry.live_variant
    win = ["tp3", 3.0, 2, 100.0, 1.0]
    sl = ["sl", -1.0, 1, 100.0, 1.0]
    xs = [
        _setup(15, 1, "pullback", True, {live: win, "fixed": ["expired", 0.0, 0, 100.0, 1.0]}),
        _setup(16, -1, "breakout", False, {live: sl, "fixed": sl}),
        _setup(17, 1, "pullback", False, {live: ["expired", 0.0, 0, 100.0, 1.0], "fixed": sl}),
    ]
    rep = report(xs, cfg)
    assert rep["setups"] == 3
    row = {r["name"]: r for r in rep["all"]}
    assert row[live]["live"] and row[live]["plans"] == 3 and row[live]["fills"] == 2
    assert row[live]["runs"] == 1 and row[live]["caught"] == 1 and row[live]["false_entries"] == 1
    assert row["fixed"]["fills"] == 2 and row["fixed"]["caught"] == 0
    assert {r["name"]: r["plans"] for r in rep["pullback"]}[live] == 2
    assert {r["name"]: r["plans"] for r in rep["short"]}[live] == 1
    first = {r["name"]: r["plans"] for r in rep["first half"]}[live]
    second = {r["name"]: r["plans"] for r in rep["second half"]}[live]
    assert (first, second) == (1, 2)  # mid day is the 16th

    out = tmp_path / "s.jsonl"
    dump(xs, str(out))
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3 and lines[0]["day"] == "2026-12-15" and lines[0]["variants"][live][0] == "tp3"
