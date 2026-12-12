from datetime import UTC, timedelta

from app.ingest.kite_stream import Tick
from app.ingest.market_data import MarketDataService, StreamInstrument
from tests.test_candles import ist


class FakeSink:
    def __init__(self):
        self.bars, self.events, self.ltp, self.status = [], [], {}, []

    async def write_bars(self, bars):
        self.bars += bars

    async def publish_closed(self, interval, ts, count):
        self.events.append((interval, ts, count))

    async def set_ltp(self, prices):
        self.ltp.update(prices)

    async def set_feed_status(self, status, detail):
        self.status.append(status)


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
