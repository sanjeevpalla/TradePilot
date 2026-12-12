from datetime import UTC, datetime, time, timedelta

from app.core.clock import IST
from app.ingest.candles import Aggregator, Bar, MinuteBarBuilder, floor_ts, resample


def ist(h, m, s=0):
    return datetime(2026, 12, 14, h, m, s, tzinfo=IST)


def builder():
    return MinuteBarBuilder(time(9, 15), time(15, 30), "kite")


def test_floor_ts_on_ist_boundaries():
    assert floor_ts(ist(9, 17, 59), 5) == ist(9, 15).astimezone(UTC)
    assert floor_ts(ist(9, 29, 59), 15) == ist(9, 15).astimezone(UTC)
    assert floor_ts(ist(9, 30), 15) == ist(9, 30).astimezone(UTC)


def test_preopen_tick_makes_first_bar_complete_and_volume_is_from_cumulative():
    b = builder()
    assert b.on_tick("X", ist(9, 7), 100, 5_000, None) == []  # pre-open: baseline only
    b.on_tick("X", ist(9, 15, 1), 101, 5_100, None)
    b.on_tick("X", ist(9, 15, 30), 103, 5_400, None)
    b.on_tick("X", ist(9, 15, 59), 99, 5_500, None)
    closed = b.on_tick("X", ist(9, 16, 2), 100, 5_600, None)
    assert closed == [Bar("X", "1m", ist(9, 15).astimezone(UTC), 101, 103, 99, 99, 500, None, "kite")]
    assert b.first_minute["X"] == ist(9, 15).astimezone(UTC)


def test_first_bar_after_joining_mid_session_is_dropped():
    b = builder()
    b.on_tick("X", ist(10, 0, 30), 100, 9_000, None)
    assert b.on_tick("X", ist(10, 1, 1), 101, 9_100, None) == []  # 10:00 bar partial
    closed = b.on_tick("X", ist(10, 2, 0), 102, 9_300, None)
    assert closed[0].ts == ist(10, 1).astimezone(UTC) and closed[0].volume == 100  # 9_000 -> 9_100


def test_index_bars_without_volume():
    b = builder()
    b.on_tick("NIFTY", ist(9, 14, 59), 24000, None, None)
    b.on_tick("NIFTY", ist(9, 15, 10), 24010, None, None)
    closed = b.on_tick("NIFTY", ist(9, 16, 0), 24020, None, None)
    assert closed[0].volume == 0 and closed[0].c == 24010


def test_clock_close_after_grace_and_no_bars_outside_session():
    b = builder()
    b.on_tick("X", ist(9, 10), 100, 10, None)
    b.on_tick("X", ist(9, 15, 5), 100, 20, None)
    assert b.close_due(ist(9, 16, 1), grace_s=2) == []
    assert len(b.close_due(ist(9, 16, 2), grace_s=2)) == 1
    assert b.on_tick("X", ist(15, 30, 0), 100, 30, None) == []  # after close


def test_late_tick_is_ignored():
    b = builder()
    b.on_tick("X", ist(9, 14), 100, 10, None)
    b.on_tick("X", ist(9, 15, 30), 100, 20, None)
    b.on_tick("X", ist(9, 16, 1), 105, 30, None)
    assert b.on_tick("X", ist(9, 15, 59), 999, 31, None) == []


def m1(minute, o, h, l, c, v, sym="X"):  # noqa: E741
    return Bar(sym, "1m", ist(9, minute).astimezone(UTC), o, h, l, c, v, None, "fyers")


def test_resample_5m():
    bars = [m1(15 + i, 100 + i, 101 + i, 99 + i, 100.5 + i, 10) for i in range(10)]
    out = resample(bars, "5m")
    assert [(b.ts, b.o, b.h, b.l, b.c, b.volume) for b in out] == [
        (ist(9, 15).astimezone(UTC), 100, 105, 99, 104.5, 50),
        (ist(9, 20).astimezone(UTC), 105, 110, 104, 109.5, 50),
    ]


def test_aggregator_emits_only_buckets_seen_from_start():
    agg = Aggregator(("5m",))
    agg.add([m1(15 + i, 100, 101, 99, 100, 1) for i in range(5)])
    agg.add([m1(17 + i, 100, 101, 99, 100, 1, sym="LATE") for i in range(3)])
    first = {"X": ist(9, 15).astimezone(UTC), "LATE": ist(9, 17).astimezone(UTC)}
    out = agg.close_due(ist(9, 20, 3), 2, first)
    assert [(b.symbol, b.volume) for b in out["5m"]] == [("X", 5)]
    assert agg.close_due(ist(9, 20, 3) + timedelta(minutes=10), 2, first)["5m"] == []
