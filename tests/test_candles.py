from datetime import UTC, datetime, time, timedelta

from app.core.clock import IST
from app.ingest.candles import Aggregator, Bar, MinuteBarBuilder, floor_ts, resample, with_forming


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


def _m(h: int, mi: int, o: float, hi: float, lo: float, c: float, iv: str = "1m") -> Bar:
    ts = datetime(2026, 12, 14, h, mi, tzinfo=IST).astimezone(UTC)
    return Bar("WIPRO", iv, ts, o, hi, lo, c, 10, None, "kite")


def test_chart_view_builds_the_forming_bar_and_follows_the_price():
    close = time(15, 30)
    now = datetime(2026, 12, 14, 9, 22, 30, tzinfo=IST)
    old5 = [
        Bar(
            "WIPRO",
            "5m",
            datetime(2026, 12, 11, 15, 25, tzinfo=IST).astimezone(UTC),
            1,
            1,
            1,
            1,
            5,
            None,
            "kite",
        )
    ]
    today = [
        _m(9, 15, 197, 198, 196.5, 197.5),
        _m(9, 16, 197.5, 197.9, 197, 197.2),
        _m(9, 20, 197.2, 197.4, 197, 197.3),
    ]
    out = with_forming(old5, today, "5m", 197.6, now, close)
    assert [b.ts.astimezone(IST).strftime("%H:%M") for b in out] == ["15:25", "09:15", "09:20"]
    assert out[1].h == 198 and out[1].c == 197.2 and out[1].source == "live"
    assert out[2].c == 197.6 and out[2].h == 197.6  # the forming bar follows the live price
    # the stream already wrote 09:15: not duplicated
    stored = [*old5, _m(9, 15, 197, 198, 196.5, 197.2, "5m")]
    assert len(with_forming(stored, today, "5m", None, now, close)) == 3
    # daily: today's bar from the minutes, at the live price
    d = with_forming([], today, "1d", 197.6, now, close)
    assert len(d) == 1 and d[0].o == 197 and d[0].c == 197.6 and d[0].ts == datetime(2026, 12, 14, tzinfo=IST)
    # 1m: the minute that is forming, from the price
    m = with_forming(today, [], "1m", 197.6, now, close)
    assert m[-1].ts.astimezone(IST).strftime("%H:%M") == "09:22" and m[-1].c == 197.6
    # nothing today yet (before the open): the price is not attached to yesterday's bar
    assert with_forming(old5, [], "5m", 197.6, now, close) == old5


def test_backfill_drops_stock_bars_only_on_closing_auction_days(cfg):
    """NSE's closing auction (from 2026-08-03) has not covered every stock on every day. On an auction day
    Fyers has flat, zero-volume bars from 15:15 and the auction print, which Kite and the live feed do not:
    those are dropped. A stock that traded on to 15:30 keeps its bars, and indices are never cut."""
    from app.ingest.backfill import auction_days, derive

    def day(d: int, auction: bool) -> list[Bar]:
        start = datetime(2026, 8, d, 9, 15, tzinfo=IST)
        out = []
        for i in range(375):
            ts = start + timedelta(minutes=i)
            flat = auction and ts.astimezone(IST).time() >= time(15, 15) and i < 374
            hi = 100.0 if flat else 100.5 + (i % 3) * 0.1  # the auction print (15:29) moves
            out.append(Bar("X", "1m", ts, 100.0, hi, 100.0, 100.0, 0 if flat else 500, None, "fyers"))
        return out

    def last(bars: list[Bar], d: int, iv: str = "1m") -> str:
        return (
            max(b.ts for b in bars if b.interval == iv and b.ts.astimezone(IST).day == d)
            .astimezone(IST)
            .strftime("%H:%M")
        )

    bars = day(20, auction=True) + day(21, auction=False)
    assert auction_days(bars) == {datetime(2026, 8, 20, tzinfo=IST).date()}
    stock = derive(bars, cfg, stock=True)
    assert (
        last(stock, 20) == "15:14" and last(stock, 20, "5m") == "15:10" and last(stock, 20, "15m") == "15:00"
    )
    assert last(stock, 21) == "15:29"  # traded on: kept
    assert last(derive(bars, cfg), 20) == "15:29"  # an index: never cut
