from datetime import UTC, timedelta

from app.ingest.kite_stream import Tick
from app.ingest.market_data import GAPFILL_LAG, MarketDataService, StreamInstrument, gapfill_window
from tests.test_candles import ist


def test_gapfill_covers_the_minute_the_stream_joins():
    # restart at 10:11:02: the stream drops the partial 10:11 bar, so the fill runs to 10:12 once it closed
    end, at = gapfill_window(ist(10, 11, 2), ist(15, 30))
    assert end == ist(10, 12) and at == ist(10, 12) + GAPFILL_LAG
    assert gapfill_window(ist(15, 29, 50), ist(15, 30))[0] == ist(15, 30)
    assert gapfill_window(ist(15, 40), ist(15, 30))[0] == ist(15, 30)  # never past the close


class FakeSink:
    def __init__(self):
        self.bars, self.events, self.ltp, self.status, self.spread = [], [], {}, [], {}

    async def write_bars(self, bars):
        self.bars += bars

    async def publish_closed(self, interval, ts, count):
        self.events.append((interval, ts, count))

    async def set_ltp(self, prices):
        self.ltp.update(prices)

    async def set_spread(self, spreads):
        self.spread.update(spreads)

    async def set_feed_status(self, status, detail):
        self.status.append(status)

    async def minute_bars(self, symbols, start, end):
        return [b for b in self.bars if b.interval == "1m" and b.symbol in symbols and start <= b.ts < end]


def svc(cfg):
    sink = FakeSink()
    inst = [StreamInstrument("RELIANCE", 1, "EQ"), StreamInstrument("NIFTY", 2, "INDEX")]
    return MarketDataService(inst, cfg, sink), sink


async def test_ticks_to_candles_events_and_ltp(cfg):
    s, sink = svc(cfg)
    s.on_ticks([Tick(1, 100, 1000, None, ist(9, 10)), Tick(2, 24000, None, None, ist(9, 10))], ist(9, 10))
    t = ist(9, 15)
    while t < ist(9, 20, 30):  # one tick per instrument every 10 s
        s.on_ticks([Tick(1, 100 + t.minute, 1000 + t.minute * 60 + t.second, None, t),
                    Tick(2, 24000 + t.minute, None, None, t)], t)  # fmt: skip
        await s.on_clock(t)
        t += timedelta(seconds=10)
    await s.on_clock(ist(9, 20, 3))

    one_min = [b for b in sink.bars if b.interval == "1m"]
    five = [b for b in sink.bars if b.interval == "5m"]
    assert {b.symbol for b in one_min} == {"RELIANCE", "NIFTY"}
    assert len([b for b in one_min if b.symbol == "RELIANCE"]) == 5  # 09:15..09:19
    start = ist(9, 15).astimezone(UTC)
    assert {(b.symbol, b.ts) for b in five} == {("NIFTY", start), ("RELIANCE", start)}
    assert ("5m", five[0].ts, 2) in sink.events
    assert sink.ltp["RELIANCE"] == 120


async def test_watchdog_reports_down_then_up(cfg):
    s, sink = svc(cfg)
    s.on_ticks([Tick(1, 100, 1000, None, ist(10, 0))], ist(10, 0))
    await s.on_clock(ist(10, 0, 5))
    await s.on_clock(ist(10, 0, 40))  # 40 s silence > 30 s
    s.on_ticks([Tick(1, 101, 1010, None, ist(10, 0, 41))], ist(10, 0, 41))
    await s.on_clock(ist(10, 0, 42))
    assert sink.status == ["up", "down", "up"]


async def test_bar_joined_mid_way_is_completed_from_stored_minutes(cfg):
    """A reconnect at 09:17: the gap-fill stored 09:15 and 09:16, the stream the rest. The 09:15 5m bar is
    rebuilt from the stored minutes and announced, instead of being lost until the EOD reconcile."""
    from app.ingest.candles import Bar

    s, sink = svc(cfg)
    for m in (15, 16):  # what the gap-fill stored
        ts = ist(9, m).astimezone(UTC)
        sink.bars.append(Bar("RELIANCE", "1m", ts, 90, 95, 89, 91, 10, None, "kite"))
    s.on_ticks([Tick(1, 100, 1000, None, ist(9, 16, 59))], ist(9, 16, 59))  # joins: baseline for volume
    t = ist(9, 17)
    while t < ist(9, 20, 30):
        s.on_ticks([Tick(1, 100 + t.minute, 1000 + t.minute * 60 + t.second, None, t)], t)
        await s.on_clock(t)
        t += timedelta(seconds=10)
    five = [b for b in sink.bars if b.interval == "5m" and b.symbol == "RELIANCE"]
    assert len(five) == 1 and five[0].ts == ist(9, 15).astimezone(UTC)
    assert five[0].o == 90 and five[0].h >= 119 and five[0].l == 89  # the stored minutes are in it
    assert ("5m", five[0].ts, 1) in sink.events  # announced: the scheduled pipeline run happens


async def test_no_false_alarm_right_after_connecting(cfg):
    s, sink = svc(cfg)
    await s.on_clock(ist(10, 0))  # connected, no tick yet
    await s.on_clock(ist(10, 0, 10))
    assert sink.status == []
    await s.on_clock(ist(10, 0, 31))  # still nothing after the alert window: down
    assert sink.status == ["down"]


async def test_spread_is_the_median_of_recent_ticks(cfg):
    s, sink = svc(cfg)
    t = ist(9, 30)
    for i, (bid, ask) in enumerate([(100.0, 100.1), (100.0, 100.02), (100.0, 100.04), (100.0, None)]):
        s.on_ticks([Tick(1, 100, 1000 + i, None, t, bid, ask), Tick(2, 24000, None, None, t)], t)
    await s.on_clock(t)
    # 0.1%, 0.02%, 0.04% of the mid (one-sided tick skipped): median 0.04%; indices have no depth
    assert sink.spread == {"RELIANCE": round(0.04 / 100.02 * 100, 5)}
