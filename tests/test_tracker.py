"""Card lifecycle (HLD §7.3) on synthetic 1-minute candles, pure."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.delivery.tracker import Levels, cancelled, track
from tests.test_reaction import IST, B

T0 = datetime(2026, 12, 14, 10, 30, tzinfo=IST)
# R = 2 from the worst fill 100: targets at 2R, 2.5R and 3R
LONG = Levels(
    1, 99.0, 100.0, 98.0, (104.0, 105.0, 106.0), T0 + timedelta(minutes=45), T0.replace(hour=15, minute=15)
)
SHORT = Levels(-1, 100.0, 101.0, 102.0, (96.0, 95.0, 94.0), LONG.valid_until, LONG.force_exit_at)


def bars(*hl: tuple[float, float], start: datetime = T0) -> list[B]:
    out = []
    for i, (lo, hi) in enumerate(hl):
        out.append(B(start + timedelta(minutes=i), (lo + hi) / 2, hi, lo, (lo + hi) / 2, 100))
    return out


def now_after(bs) -> datetime:
    return bs[-1].ts + timedelta(minutes=1)


def test_full_ladder_books_equal_parts():
    bs = bars((100.5, 101), (99.8, 100.4), (100.5, 104.2), (104.5, 105.1), (104.6, 106.1))
    tr = track(LONG, bs, now_after(bs))
    assert [e[1] for e in tr.events] == ["triggered", "tp1", "tp2", "tp3", "target"]
    assert tr.status == "target" and tr.targets_hit == 3 and tr.exit_orders == 3
    assert tr.r_multiple == pytest.approx(2.5)


def test_stop_before_tp1_break_even_and_trailing_stop():
    bs = bars((99.5, 100.2), (97.9, 99.0))
    tr = track(LONG, bs, now_after(bs))
    assert tr.status == "sl" and tr.r_multiple == -1.0 and tr.exit_orders == 1
    bs = bars((99.5, 100.2), (100.5, 104.1), (99.9, 103.0))  # TP1, then back to entry
    tr = track(LONG, bs, now_after(bs))
    assert (
        tr.status == "break_even" and tr.r_multiple == pytest.approx(2 / 3, abs=1e-3) and tr.exit_orders == 2
    )
    bs = bars((99.5, 100.2), (100.5, 105.1), (103.9, 104.5))  # TP1 + TP2, then back to TP1
    tr = track(LONG, bs, now_after(bs))
    assert tr.status == "trail_stop" and tr.targets_hit == 2
    assert tr.r_multiple == pytest.approx((2 + 2.5 + 2) / 3, abs=1e-3)
    # both stop and TP1 inside one candle: the stop is assumed first
    bs = bars((99.5, 100.2), (97.5, 104.5))
    assert track(LONG, bs, now_after(bs)).status == "sl"


def test_single_target_closes_whole():
    one = Levels(1, 99.0, 100.0, 98.0, (104.0,), LONG.valid_until, LONG.force_exit_at)
    bs = bars((99.5, 100.2), (100.5, 104.1))
    tr = track(one, bs, now_after(bs))
    assert tr.status == "target" and tr.r_multiple == pytest.approx(2.0) and tr.exit_orders == 1


def test_expiry_and_untriggered_states():
    bs = bars(*[(100.5, 101)] * 50)  # never back into the zone
    tr = track(LONG, bs, now_after(bs))
    assert tr.status == "expired" and tr.r_multiple == 0.0 and tr.closed_at == LONG.valid_until
    bs = bars((100.5, 101), (100.6, 101.2))
    assert track(LONG, bs, now_after(bs)).status == "new"  # still waiting, inside validity


def test_force_exit_at_1515():
    end = T0.replace(hour=15, minute=15)
    late = Levels(1, 99.0, 100.0, 98.0, (104.0,), T0.replace(hour=15, minute=0), end)
    start = T0.replace(hour=14, minute=50)
    bs = bars(*[(99.5, 100.5)] + [(100.2, 100.8)] * 30, start=start)
    tr = track(late, bs, now_after(bs))
    assert tr.status == "force_exit" and tr.closed_at == late.force_exit_at
    assert tr.r_multiple == pytest.approx((100.5 - 100) / 2)


def test_short_mirror():
    bs = bars((100.6, 101.2), (95.9, 100.5), (93.9, 97.0))
    tr = track(SHORT, bs, now_after(bs))
    assert [e[1] for e in tr.events] == ["triggered", "tp1", "tp2", "tp3", "target"]
    assert tr.r_multiple == pytest.approx(2.5)  # from the worst fill 100


def test_realistic_fill_waits_for_the_trader():
    """HLD §10.0: only candles from ``tradable_from`` on can fill; a zone touched only before is missed."""
    from dataclasses import replace

    late = replace(LONG, tradable_from=T0 + timedelta(minutes=2))
    # in the zone at once, then gone up and never back: missed, not expired, and no trade
    bs = bars((99.5, 100.2), (100.5, 101.0), *[(101.5, 102.0)] * 50)
    tr = track(late, bs, now_after(bs))
    assert tr.status == "missed" and tr.r_multiple == 0.0 and tr.exit_orders == 0 and tr.triggered_at is None
    assert track(LONG, bs, now_after(bs)).status != "missed"  # without the delay it would have filled
    # back in the zone after the delay: filled there
    bs = bars((99.5, 100.2), (100.5, 101.0), (99.8, 100.3), (100.5, 104.2))
    tr = track(late, bs, now_after(bs))
    assert tr.triggered_at == T0 + timedelta(minutes=2) and tr.status == "tp1"
    # never touched at all: expired as before
    bs = bars(*[(101.5, 102.0)] * 50)
    assert track(late, bs, now_after(bs)).status == "expired"


def test_waiting_cards_cancelled_once_the_day_trades_are_taken():
    from dataclasses import replace

    from app.delivery.tracker import apply_cutoff, daily_cutoff

    t = T0 + timedelta(minutes=10)
    assert daily_cutoff({1: t}, 2) is None  # one of two taken: nothing to cancel
    # cards 1 and 3 fill at 10:40; card 2 fills the same minute but is the later card (ties by id)
    cut = daily_cutoff({3: t, 1: t, 2: t + timedelta(minutes=1), 4: t}, 2)
    assert cut is not None and cut.at == t and cut.allowed == {1, 3}
    waiting = bars(*[(101.5, 102.0)] * 20)  # never in the zone yet
    tr = apply_cutoff(LONG, track(LONG, waiting, now_after(waiting)), cut, 5, T0)
    assert tr.status == "cancelled" and tr.closed_at == t and tr.r_multiple == 0.0 and tr.exit_orders == 0
    assert tr.final and tr.events == [(t, "cancelled", LONG.entry)]
    # the same minute as the last allowed entry, but a later card: cancelled too
    at_cut = bars(*[(101.5, 102.0)] * 10, (99.5, 100.2), *[(100.2, 101.0)] * 5)
    assert apply_cutoff(LONG, track(LONG, at_cut, now_after(at_cut)), cut, 4, T0).status == "cancelled"
    # one of the day's trades: untouched
    assert apply_cutoff(LONG, track(LONG, at_cut, now_after(at_cut)), cut, 1, T0).status == "triggered"
    # entered before the limit was reached (the trader did not take it): untouched
    early = bars((99.5, 100.2), *[(100.2, 101.0)] * 15)
    assert apply_cutoff(LONG, track(LONG, early, now_after(early)), cut, 6, T0).status == "triggered"
    # already expired before the cut-off: stays expired
    short = replace(LONG, valid_until=T0 + timedelta(minutes=5))
    gone = bars(*[(101.5, 102.0)] * 20)
    assert apply_cutoff(short, track(short, gone, now_after(gone)), cut, 7, T0).status == "expired"
    # a card issued after the cut-off is cancelled when it was issued
    late = T0 + timedelta(minutes=12)
    assert apply_cutoff(LONG, track(LONG, [], late), cut, 8, late).closed_at == late


def test_entry_opens_after_the_card_candle():
    """Candles before ``entry_from`` are ignored: a spike through the zone neither fills nor is missed."""
    from dataclasses import replace

    wait = replace(LONG, entry_from=T0 + timedelta(minutes=5), tradable_from=T0 + timedelta(minutes=2))
    # through the zone and the stop in the card's own candle, then never back: expired, not missed
    spike = [(97.5, 100.5), (99.0, 99.8), (98.5, 99.2)]
    bs = bars(*spike, *[(101.5, 102.0)] * 50)
    tr = track(wait, bs, now_after(bs))
    assert tr.status == "expired" and tr.triggered_at is None
    assert track(LONG, bs, now_after(bs)).status == "sl"  # filled in the spike without the wait
    # back in the zone once the candle has closed: filled there
    bs = bars(*spike, (101.0, 101.5), (101.0, 101.5), (99.8, 100.3), (100.5, 104.2))
    tr = track(wait, bs, now_after(bs))
    assert tr.triggered_at == T0 + timedelta(minutes=5) and tr.status == "tp1"


def test_paper_journal_takes_the_card_at_the_tracker_fills():
    from types import SimpleNamespace

    from app.db.models import Journal
    from app.delivery.tracking import paper_journal, paper_may_write

    card = SimpleNamespace(qty=90, r=2.0)
    bs = bars((100.5, 101), (99.8, 100.4))
    assert paper_journal(card, LONG, track(LONG, bars((100.5, 101)), T0 + timedelta(minutes=2))) is None
    v = paper_journal(card, LONG, track(LONG, bs, now_after(bs)))
    assert v == {"taken": True, "source": "paper", "order_ts": bs[1].ts, "entry_fill_ts": bs[1].ts,
                 "entry_fill": 100.0, "entry_qty": 90}  # fmt: skip
    bs = bars((99.5, 100.2), (100.5, 104.1), (99.9, 103.0))  # TP1, then back to entry: +2/3 R
    v = paper_journal(card, LONG, track(LONG, bs, now_after(bs)))
    assert v["exit_reason"] == "break_even" and v["exit_qty"] == 90
    assert v["r_multiple"] == pytest.approx(2 / 3, abs=1e-3) and v["exit_fill"] == pytest.approx(
        101.334, abs=1e-3
    )
    assert v["pnl"] == pytest.approx(2 / 3 * 2 * 90, abs=0.5)
    bs = bars((100.0, 100.8), (101.9, 102.5))  # Short: stopped at 102 from the worst fill 100
    v = paper_journal(card, SHORT, track(SHORT, bs, now_after(bs)))
    assert (
        v["entry_fill"] == 100.0
        and v["exit_fill"] == 102.0
        and v["pnl"] == -180.0
        and v["exit_reason"] == "sl"
    )
    # the trader's own Taken / Skipped and Kite fills are never overwritten
    assert paper_may_write(None) and paper_may_write(Journal(source="paper", taken=True))
    assert paper_may_write(Journal(source="manual", taken=None))  # only notes so far
    assert not paper_may_write(Journal(source="manual", taken=False))
    assert not paper_may_write(Journal(source="kite", taken=None))


def test_fit_qty_cuts_to_the_capital_left():
    from app.delivery.tracker import fit_qty

    assert fit_qty(231, 190_000, 1341.6) == 141  # what Rs 1.9 lakh buys at the entry
    assert fit_qty(10, 5_000, 100.0) == 10  # room for all of it: unchanged
    assert fit_qty(10, 0, 100.0) == 0 and fit_qty(10, -500, 100.0) == 0  # pool full (or over)
    assert fit_qty(10, 5_000, 0.0) == 0


def test_cancel_reason():
    from app.delivery.tracking import cancel_reason

    off = cancelled(LONG, T0)
    live = track(LONG, [], T0)
    assert cancel_reason(off, capital=True, by_cutoff=False, guarded=False) == "capital"
    assert cancel_reason(off, capital=False, by_cutoff=True, guarded=True) == "trade_limit"  # the cut-off won
    assert cancel_reason(off, capital=False, by_cutoff=False, guarded=True) == "trend_guard"
    assert cancel_reason(live, capital=False, by_cutoff=False, guarded=False) is None
