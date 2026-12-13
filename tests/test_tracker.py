"""Card lifecycle (HLD §7.3) on synthetic 1-minute candles, pure."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.delivery.tracker import Levels, track
from tests.test_reaction import IST, B

T0 = datetime(2026, 12, 14, 10, 30, tzinfo=IST)
LONG = Levels(1, 99.0, 100.0, 98.0, 102.0, 104.0, T0 + timedelta(minutes=45), T0.replace(hour=15, minute=15))
SHORT = Levels(-1, 100.0, 101.0, 102.0, 98.0, 96.0, LONG.valid_until, LONG.force_exit_at)


def bars(*hl: tuple[float, float], start: datetime = T0) -> list[B]:
    out = []
    for i, (lo, hi) in enumerate(hl):
        out.append(B(start + timedelta(minutes=i), (lo + hi) / 2, hi, lo, (lo + hi) / 2, 100))
    return out


def now_after(bs) -> datetime:
    return bs[-1].ts + timedelta(minutes=1)


def test_full_winner_books_half_at_tp1():
    bs = bars((100.5, 101), (99.8, 100.4), (100.5, 102.2), (101, 104.1))
    tr = track(LONG, bs, now_after(bs))
    assert [e[1] for e in tr.events] == ["triggered", "tp1", "tp2"]
    assert tr.status == "tp2" and tr.r_multiple == pytest.approx(0.5 * 1 + 0.5 * 2)  # R = 2


def test_stop_before_tp1_and_break_even_after():
    bs = bars((99.5, 100.2), (97.9, 99.0))
    assert track(LONG, bs, now_after(bs)).r_multiple == -1.0
    bs = bars((99.5, 100.2), (100.5, 102.1), (99.9, 101.0))
    tr = track(LONG, bs, now_after(bs))
    assert tr.status == "break_even" and tr.r_multiple == pytest.approx(0.5)
    # both stop and TP1 inside one candle: the stop is assumed first
    bs = bars((99.5, 100.2), (97.5, 102.5))
    assert track(LONG, bs, now_after(bs)).status == "sl"


def test_expiry_and_untriggered_states():
    bs = bars(*[(100.5, 101)] * 50)  # never back into the zone
    tr = track(LONG, bs, now_after(bs))
    assert tr.status == "expired" and tr.r_multiple == 0.0 and tr.closed_at == LONG.valid_until
    bs = bars((100.5, 101), (100.6, 101.2))
    assert track(LONG, bs, now_after(bs)).status == "new"  # still waiting, inside validity


def test_force_exit_at_1515():
    end = T0.replace(hour=15, minute=15)
    late = Levels(1, 99.0, 100.0, 98.0, 102.0, 104.0, T0.replace(hour=15, minute=0), end)
    start = T0.replace(hour=14, minute=50)
    bs = bars(*[(99.5, 100.5)] + [(100.2, 100.8)] * 30, start=start)
    tr = track(late, bs, now_after(bs))
    assert tr.status == "force_exit" and tr.closed_at == late.force_exit_at
    assert tr.r_multiple == pytest.approx((100.5 - 100) / 2)


def test_short_mirror():
    bs = bars((100.6, 101.2), (97.9, 100.5), (95.9, 98.0))
    tr = track(SHORT, bs, now_after(bs))
    assert [e[1] for e in tr.events] == ["triggered", "tp1", "tp2"]
    assert tr.r_multiple == pytest.approx(0.5 * 1 + 0.5 * 2)  # R = 2 from the worst fill 100
