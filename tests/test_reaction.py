"""Market reaction (HLD §5.3.2) and regime (HLD §5.3.3) rules on synthetic candles, pure."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.core.config import ReactionConfig, RegimeConfig
from app.intel.regime import classify, percentile_rank, resample
from app.reaction.features import compute_reaction, in_session

IST = ZoneInfo("Asia/Kolkata")
OPEN = time(9, 15)


@dataclass
class B:
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: int


def day_bars(d: date, closes: list[float], vols: list[int] | int = 1000) -> list[B]:
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        v = vols if isinstance(vols, int) else vols[i]
        ts = datetime.combine(d, OPEN, IST) + timedelta(minutes=5 * i)
        out.append(B(ts, prev, max(prev, c) + 0.05, min(prev, c) - 0.05, c, v))
        prev = c
    return out


def zigzag(n: int, base: float = 100.0) -> list[float]:
    return [base + (0.1 if i % 2 else 0.0) for i in range(n)]


DAYS = [date(2026, 11, 2) + timedelta(days=i) for i in range(22)]  # 21 history days + the event day
EVENT_DAY = DAYS[-1]
PUB = datetime.combine(EVENT_DAY, time(10, 0), IST)  # bar 9 opens at 10:00


def history(index: bool = False) -> list[B]:
    bars: list[B] = []
    for d in DAYS[:-1]:
        bars += day_bars(d, zigzag(75, 20000.0 if index else 100.0))
    return bars


def event_day(after: list[float], before: list[float] | None = None, vol_after: int = 3000) -> list[B]:
    before = before or zigzag(9)
    vols = [1000] * len(before) + [vol_after] * len(after)
    return day_bars(EVENT_DAY, before + after, vols)


def run(bars, *, direction=1, daily=(), index_daily=(), oos=False, pub=PUB):
    """Nifty stays flat over the same candles, so every stock move is abnormal."""
    idx = history(True) + day_bars(EVENT_DAY, zigzag(len(bars) - 75 * 21, 20000.0))
    t = bars[-1].ts + timedelta(minutes=5)
    cfg = ReactionConfig()
    avail = pub + timedelta(seconds=40)
    return compute_reaction("TEST", direction, pub, avail, t, cfg, IST, bars=bars, index_bars=idx,
                            daily=daily, index_daily=index_daily, out_of_session=oos)  # fmt: skip


def test_confirming_with_volume_and_late():
    bars = history() + event_day([100.2, 100.4, 100.6, 100.8, 101.0, 101.2])
    r = run(bars)
    assert r.state == "confirming", r
    assert r.rvol == pytest.approx(3.0)
    assert r.abnormal_nifty_atr > 0.5
    assert r.late and r.move_atr > 2  # Spec v2 §7.5: S is halved on the card
    assert r.active


def test_contradicting_and_quiet():
    falling = [99.8, 99.6, 99.4, 99.2]
    assert run(history() + event_day(falling)).state == "contradicting"
    assert run(history() + event_day(falling), direction=-1).state == "confirming"
    # the same move on ordinary volume is not a reaction yet
    quiet = run(history() + event_day(falling, vol_after=1000))
    assert quiet.state == "unreacted" and quiet.rvol == pytest.approx(1.0)
    assert run(history() + event_day(falling), direction=0).state == "unreacted"


def test_priced_in_by_last_hour_drift():
    before = [100 + 0.15 * i for i in range(9)]  # +1.2 into the news, Nifty flat
    r = run(history() + event_day([101.3, 101.3], before=before))
    assert r.state == "priced_in"
    assert r.pre_drift_60m_atr >= 2.0
    assert "last-hour drift" in r.reasons[0]


def test_priced_in_by_gap_after_overnight_news():
    pub = datetime.combine(EVENT_DAY, time(7, 30), IST)
    daily = [B(datetime.combine(d, time.min, IST), 100, 101, 99, 100, 75000) for d in DAYS[:-1]]
    idx_daily = [B(x.ts, 20000, 20200, 19800, 20000, 0) for x in daily]
    bars = history() + day_bars(EVENT_DAY, [101.8, 101.9, 102.0, 101.9], [3000] * 4)
    bars[-4].o = 101.5  # gap up 1.5% on a 100.0 close: 0.75 daily ATR (2.0)
    r = run(bars, daily=daily, index_daily=idx_daily, oos=True, pub=pub)
    assert r.atr_daily == pytest.approx(2.0, abs=0.05)
    assert r.gap_pct == pytest.approx(1.5, abs=0.01)
    assert r.state == "priced_in" and "gap" in r.reasons[0]
    assert not in_session(pub, IST, OPEN, time(15, 30), lambda d: True)


def test_no_candles_after_the_news():
    bars = history() + day_bars(EVENT_DAY, zigzag(5))  # last bar closes 09:40, news at 10:00
    r = run(bars)
    assert r.state == "unreacted" and r.abnormal_nifty_atr is None
    assert any("no closed candle" in n for n in r.notes)


# -- regime ----------------------------------------------------------------------------------------------


def test_resample_to_15_minutes():
    bars = day_bars(EVENT_DAY, [1, 2, 3, 4, 5, 6, 7])
    agg = resample(bars, 15, IST, OPEN)
    assert [(a.o, a.c) for a in agg] == [(1, 3), (3, 6)]  # the 7th bar's bucket is not complete yet
    assert agg[0].h == 3.05 and agg[0].volume == 3000
    assert agg[1].ts.astimezone(IST).time() == time(9, 30)


def trend_bars(n: int, step: float) -> list:
    five = [b for i in range(n) for b in day_bars(DAYS[i], [100 + step * (75 * i + j) for j in range(75)])]
    return resample(five, 15, IST, OPEN)


T = datetime(2026, 11, 24, 12, 0, tzinfo=IST)


def test_regime_labels():
    cfg = RegimeConfig()
    calm = [14.0 + 0.01 * i for i in range(250)]
    up = trend_bars(5, 0.05)
    r = classify(cfg, T, bias_label="neutral", vix=14.5, vix_change_pct=1, vix_history=calm, nifty15=up)
    assert r.label == "trending" and r.trend == "up" and r.adx >= 25
    assert classify(cfg, T, bias_label="risk_off", vix=14.5, vix_change_pct=1, vix_history=calm, nifty15=up
                    ).label == "risk_off"  # fmt: skip
    assert classify(cfg, T, bias_label=None, vix=17, vix_change_pct=16, vix_history=calm, nifty15=up
                    ).reasons == ["India VIX up 16.0% on the day"]  # fmt: skip
    hv = classify(cfg, T, bias_label=None, vix=16.6, vix_change_pct=2, vix_history=calm, nifty15=up)
    assert hv.label == "high_vol" and hv.vix_percentile == 100
    flat = resample([b for i in range(5) for b in day_bars(DAYS[i], zigzag(75))], 15, IST, OPEN)
    assert classify(cfg, T, bias_label=None, vix=14.5, vix_change_pct=0, vix_history=calm, nifty15=flat
                    ).label == "range"  # fmt: skip
    unk = classify(cfg, T, bias_label=None, vix=None, vix_change_pct=None, vix_history=[], nifty15=[])
    assert unk.label == "unknown" and len(unk.notes) == 1
    short = classify(cfg, T, bias_label=None, vix=30, vix_change_pct=0, vix_history=calm[:10], nifty15=flat)
    assert short.label == "range" and "high_vol not judged" in short.notes[0]
    ev = classify(cfg, T, bias_label=None, vix=None, vix_change_pct=None, vix_history=[], nifty15=flat,
                  event_reasons=["repo rate: RBI keeps repo rate unchanged"])  # fmt: skip
    assert ev.event_day


def test_percentile_rank():
    assert percentile_rank([1, 2, 3, 4], 3.5) == 75
    assert percentile_rank([1, 2, 3, 4], 0) == 0


def test_event_day_keywords_skip_commentary():
    from app.core.config import load_config
    from tests.conftest import ROOT

    kw = load_config(ROOT / "config" / "tradepilot.yaml").config.regime.event_day_keywords

    def hit(h: str) -> bool:
        return any(k in h.casefold() for k in kw)

    assert hit("RBI keeps repo rate unchanged at 5.5%, stance neutral")
    assert hit("RBI cuts repo rate by 25 bps")
    assert not hit("Rate Cuts Off The Table: Why RBI Could Hike Repo Rate To 6.25% Even If The Fed Pauses")
    assert not hit("Budget 2027: CII Pitches 4% Fiscal Deficit, Rs 12.7-Lakh-Crore Capex")
