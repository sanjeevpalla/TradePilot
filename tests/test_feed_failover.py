"""Fyers backup feed (HLD §11): socket protocol, failover decisions, gating, what the backup streams."""

from __future__ import annotations

import asyncio
import json
import struct
from datetime import UTC, date, datetime, time, timedelta

import httpx
import pytest
from websockets.asyncio.server import serve

from app.core.clock import IST, SimClock
from app.ingest import fyers_stream as fs
from app.ingest.candles import Bar
from app.ingest.feed_failover import FYERS, KITE, FeedArbiter, GatedSink, ceil_ts, choose_backup

DAY = date(2026, 12, 16)


def at(hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(2026, 12, 16, hh, mm, ss, tzinfo=IST)


# -- socket protocol ----------------------------------------------------------------------------------


def snapshot(topic_id: int, name: str, vals: list[int], precision: int = 2) -> bytes:
    out = bytes([83]) + struct.pack(">H", topic_id) + bytes([len(name)]) + name.encode()
    out += bytes([len(vals)]) + struct.pack(f">{len(vals)}i", *vals) + b"\x00\x00"
    out += struct.pack(">H", 1) + bytes([precision])
    for s in (b"10", b"2885", b"RELIANCE-EQ"):
        out += bytes([len(s)]) + s
    return out


def update(topic_id: int, vals: list[int]) -> bytes:
    return (
        bytes([85]) + struct.pack(">H", topic_id) + bytes([len(vals)]) + struct.pack(f">{len(vals)}i", *vals)
    )


def data_msg(*entries: bytes, number: int = 1) -> bytes:
    body = struct.pack(">BI", 6, number) + struct.pack(">H", len(entries)) + b"".join(entries)
    return struct.pack(">H", len(body)) + body


def reply(kind: int, *fields: tuple[int, bytes]) -> bytes:
    body = bytes([kind, len(fields)]) + b"".join(fs._field(i, v) for i, v in fields)
    return struct.pack(">H", len(body)) + body


N = fs.NONE
TS = int(datetime(2026, 12, 16, 4, 0, 5, tzinfo=UTC).timestamp())  # 09:30:05 IST


def scrip(ltp: int, vol: int, oi: int = N) -> list[int]:
    v = [N] * len(fs.SCRIP_FIELDS)
    v[0], v[1], v[3], v[12] = ltp, vol, TS, oi
    return v


def test_decoder_snapshot_then_updates():
    dec = fs.Decoder({"sf|nse_cm|2885": 11, "sf|nse_fo|52345": 22, "if|nse_cm|Nifty 50": 33})
    msg = data_msg(
        snapshot(1, "sf|nse_cm|2885", scrip(127105, 1000)),
        snapshot(2, "sf|nse_fo|52345", scrip(127500, 50, oi=9000)),
        snapshot(3, "if|nse_cm|Nifty 50", [2590060, 2580000, TS, N, N, N]),
        snapshot(4, "sf|nse_cm|999", scrip(100, 1)),  # not ours: no tick
    )
    ticks, ack = dec.feed(msg)
    assert ack is None
    by = {t.token: t for t in ticks}
    assert set(by) == {11, 22, 33}
    assert by[11].ltp == 1271.05 and by[11].cum_volume == 1000 and by[11].oi is None
    assert by[11].ts == datetime(2026, 12, 16, 4, 0, 5, tzinfo=UTC)
    assert by[22].oi == 9000
    assert by[33].ltp == 25900.6 and by[33].cum_volume is None
    # An update repeats the fields with "unchanged" markers; only real changes make a tick.
    upd = [N] * len(fs.SCRIP_FIELDS)
    upd[0], upd[1] = 127200, 1500
    ticks, _ = dec.feed(data_msg(update(1, upd), update(2, [N] * len(fs.SCRIP_FIELDS)), number=2))
    assert [(t.token, t.ltp, t.cum_volume) for t in ticks] == [(11, 1272.0, 1500)]


def test_decoder_auth_subscription_and_limit_message():
    dec = fs.Decoder({})
    dec.feed(reply(1, (1, b"K"), (2, b"\x00\x02")))
    assert dec.authed is True and dec.ack_every == 0  # the SDK in effect never acks; neither do we
    dec.feed(reply(4, (1, b"symbol count exceeds limit: 100")))
    assert dec.subscribed is False
    dec.feed(reply(51, (1, struct.pack(">i", 51001)), (2, b"100-symbol limit"), (3, b"\x04")))
    assert dec.errors == [(51001, "100-symbol limit")]


def test_messages_are_framed_with_their_length():
    for m in (fs.auth_msg("APP-100:jwt"), fs.subscribe_msg(["sf|nse_cm|2885"]), fs.ack_msg(7)):
        assert struct.unpack(">H", m[:2])[0] == len(m) - 2
    sub = fs.subscribe_msg(["sf|nse_cm|2885", "if|nse_cm|Nifty 50"], unsubscribe=True)
    assert sub[2] == 5 and fs._fields(sub)[1][:2] == b"\x00\x02"


async def test_resolve_topics(cfg):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(200, json={"NSE:NIFTY50-INDEX": "Nifty 50"})
        assert json.loads(req.content)["symbols"]
        return httpx.Response(200, json={
            "s": "ok",
            "validSymbol": {"NSE:RELIANCE-EQ": "10100000002885", "NSE:RELIANCE26DECFUT": "101126122952345",
                            "NSE:NIFTY50-INDEX": "101000000026000", "NSE:INDIAVIX-INDEX": "101000000026017"},
            "invalidSymbol": ["NSE:BAD-EQ"],
        })  # fmt: skip

    insts = [
        fs.FyersInstrument(1, "NSE:RELIANCE-EQ"),
        fs.FyersInstrument(2, "NSE:RELIANCE26DECFUT"),
        fs.FyersInstrument(3, "NSE:NIFTY50-INDEX", "NIFTY 50"),
        fs.FyersInstrument(4, "NSE:INDIAVIX-INDEX", "INDIA VIX"),  # not in Fyers' map: exchange name
        fs.FyersInstrument(5, "NSE:BAD-EQ"),
    ]
    topics, invalid = await fs.resolve_topics(
        cfg.fyers, "APP-100", "jwt", insts, httpx.MockTransport(handler)
    )
    assert topics == {
        "sf|nse_cm|2885": 1,
        "sf|nse_fo|52345": 2,
        "if|nse_cm|Nifty 50": 3,
        "if|nse_cm|INDIA VIX": 4,
    }
    assert invalid == ["NSE:BAD-EQ"]


async def test_stream_follows_the_wanted_topics_dropping_first():
    """Against a local stand-in for Fyers' socket: auth, full mode, subscribe; when the wanted set
    changes, the dropped topics are unsubscribed before the new ones are subscribed."""
    log: list[tuple[str, list[str]]] = []

    async def server(ws):
        ids: dict[str, int] = {}
        async for m in ws:
            kind = m[2]
            if kind == 1:
                await ws.send(reply(1, (1, b"K"), (2, b"\x00\x02")))
            elif kind == 12:
                await ws.send(reply(12, (1, b"K")))
            elif kind in (4, 5):
                raw = fs._fields(m)[1]
                n, off, names = struct.unpack(">H", raw[:2])[0], 2, []
                for _ in range(n):
                    names.append(raw[off + 1 : off + 1 + raw[off]].decode())
                    off += 1 + raw[off]
                log.append(("sub" if kind == 4 else "unsub", names))
                await ws.send(reply(kind, (1, b"K")))
                if kind == 4:
                    for name in names:
                        ids.setdefault(name, len(ids) + 1)
                    await ws.send(data_msg(*(snapshot(ids[x], x, scrip(10000 + ids[x], 1)) for x in names)))

    want = {"sf|nse_cm|1": 1, "sf|nse_cm|2": 2}
    async with serve(server, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        seen: set[int] = set()

        async def run() -> None:
            async for ticks in fs.stream_ticks(f"ws://127.0.0.1:{port}", "APP-100", "jwt", lambda: want):
                seen.update(t.token for t in ticks)
                if seen == {1, 2}:
                    want.pop("sf|nse_cm|1")
                    want["sf|nse_cm|3"] = 3
                if 3 in seen:
                    return

        await asyncio.wait_for(run(), timeout=10)
    assert log == [
        ("sub", ["sf|nse_cm|1", "sf|nse_cm|2"]),
        ("unsub", ["sf|nse_cm|1"]),
        ("sub", ["sf|nse_cm|3"]),
    ]


async def test_stream_raises_on_the_plans_symbol_limit():
    async def server(ws):
        async for m in ws:
            if m[2] == 4:
                await ws.send(reply(4, (1, b"symbol count exceeds limit: 100")))
                await ws.send(reply(51, (1, struct.pack(">i", 51001)), (2, b"100-symbol limit")))
            elif m[2] == 1:
                await ws.send(reply(1, (1, b"K"), (2, b"\x00\x02")))

    async with serve(server, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        with pytest.raises(fs.FyersStreamError, match="exceeds limit: 100"):
            async for _ in fs.stream_ticks(f"ws://127.0.0.1:{port}", "A", "t", lambda: {"sf|nse_cm|1": 1}):
                pass


# -- failover decisions -------------------------------------------------------------------------------


class Writer:
    def __init__(self) -> None:
        self.status: list[tuple[str, str, str]] = []

    async def set_feed_status(self, status: str, detail: str, source: str = KITE) -> None:
        self.status.append((status, detail, source))


def arbiter(cfg, clock) -> tuple[FeedArbiter, Writer]:
    w = Writer()
    return FeedArbiter(DAY, (time(9, 15), time(15, 30)), cfg.fyers, cfg.market_data, w, clock), w


async def test_failover_and_hand_back_timeline(cfg):
    clock = SimClock(at(9, 59))
    arb, w = arbiter(cfg, clock)
    for s in range(0, 60, 5):
        arb.kite_tick(at(9, 59, s))
    arb.kite_tick(at(10, 0))
    await arb.report(KITE, "up", "")
    # Kite silent: no backup before failover_after_s (90 s), then wanted.
    assert not arb.wants_fyers(at(10, 1, 29))
    assert arb.wants_fyers(at(10, 1, 30))
    clock.set(at(10, 0, 31))
    await arb.report(KITE, "down", "no ticks")
    assert w.status[-1] == ("down", "no ticks", KITE)
    # Fyers streams: it takes over at the next minute; the candle closing at 10:02 is still Kite's.
    arb.fyers_ticking(at(10, 1, 35))
    assert arb.owner_at(at(10, 1, 59)) == KITE and arb.owner_at(at(10, 2)) == FYERS
    assert not arb.owns(FYERS, "1m", at(10, 1)) and arb.owns(FYERS, "1m", at(10, 2))
    assert arb.owns(FYERS, "5m", at(10, 0))  # closes at 10:05, under Fyers
    assert not arb.owns(FYERS, "1d", at(0, 0))  # daily candles only from the EOD reconcile
    clock.set(at(10, 2, 5))
    await arb.report(FYERS, "up", "")
    await arb.tick(at(10, 2, 5))
    assert w.status[-1] == ("up", "Fyers backup; Kite: no ticks", FYERS)
    # Kite back at 10:10: after 5 minutes without a gap, the hand-back is set for the next 15-minute mark.
    for s in range(0, 300, 10):
        arb.kite_tick(at(10, 10) + timedelta(seconds=s))
    await arb.tick(at(10, 14, 59))
    assert arb.switches[-1][1] == FYERS
    arb.kite_tick(at(10, 15))
    await arb.tick(at(10, 15))
    assert arb.switches[-1] == (at(10, 30), KITE)
    assert arb.owner_at(at(10, 29, 59)) == FYERS and arb.owner_at(at(10, 30)) == KITE
    assert arb.owns(FYERS, "15m", at(10, 15)) and arb.owns(KITE, "15m", at(10, 30))
    # Fyers stays until the candles closing at 10:30 are written, then lets go.
    for s in range(0, 900, 10):
        arb.kite_tick(at(10, 15) + timedelta(seconds=s))
    assert arb.wants_fyers(at(10, 30, 5)) and not arb.wants_fyers(at(10, 30, 8))
    await arb.report(KITE, "up", "")
    await arb.tick(at(10, 30, 1))
    assert w.status[-1] == ("up", "", KITE)


async def test_hand_back_cancelled_when_kite_drops_again(cfg):
    clock = SimClock(at(10, 0))
    arb, _ = arbiter(cfg, clock)
    arb.switches.append((at(10, 2), FYERS))
    for s in range(0, 301, 10):
        arb.kite_tick(at(10, 10) + timedelta(seconds=s))
    await arb.tick(at(10, 15, 1))
    assert arb.switches[-1] == (at(10, 30), KITE)
    await arb.tick(at(10, 15, 50))  # last Kite tick 10:15:00, 50 s ago: a gap
    assert arb.switches[-1] == (at(10, 2), FYERS)


def test_no_failover_outside_the_session_or_when_off(cfg):
    clock = SimClock(at(9, 0))
    arb, _ = arbiter(cfg, clock)
    assert not arb.wants_fyers(at(9, 10))  # pre-open: silence counts from 09:15
    assert not arb.wants_fyers(at(9, 16, 29)) and arb.wants_fyers(at(9, 16, 30))
    assert not arb.wants_fyers(at(15, 40))
    off = FeedArbiter(DAY, (time(9, 15), time(15, 30)), cfg.fyers.model_copy(update={"backup_feed": False}),
                      cfg.market_data, Writer(), clock)  # fmt: skip
    assert not off.wants_fyers(at(11, 0))


class Inner:
    def __init__(self) -> None:
        self.bars: list[Bar] = []
        self.closed: list[tuple[str, datetime]] = []
        self.ltp: list[dict[str, float]] = []

    async def write_bars(self, bars):
        self.bars += bars

    async def publish_closed(self, interval, ts, count):
        self.closed.append((interval, ts))

    async def set_ltp(self, prices):
        self.ltp.append(prices)

    async def set_spread(self, spreads):
        self.ltp.append({f"spread:{k}": v for k, v in spreads.items()})

    async def minute_bars(self, symbols, start, end):
        return []


def bar(interval: str, start: datetime, source: str) -> Bar:
    return Bar("RELIANCE", interval, start, 1, 1, 1, 1, 1, None, source)


async def test_gated_sinks_write_only_what_their_feed_owns(cfg):
    clock = SimClock(at(10, 3))
    arb, _ = arbiter(cfg, clock)
    arb.switches.append((at(10, 2), FYERS))
    inner = Inner()
    kite, fyers = GatedSink(inner, arb, KITE), GatedSink(inner, arb, FYERS)
    await kite.write_bars(
        [bar("1m", at(10, 1), KITE), bar("1m", at(10, 2), KITE), bar("5m", at(10, 0), KITE)]
    )
    await fyers.write_bars([bar("1m", at(10, 2), FYERS), bar("5m", at(10, 0), FYERS)])
    assert [(b.interval, b.ts.astimezone(IST).strftime("%H:%M"), b.source) for b in inner.bars] == [
        ("1m", "10:01", KITE), ("1m", "10:02", FYERS), ("5m", "10:00", FYERS),
    ]  # fmt: skip
    await kite.publish_closed("1m", at(10, 2), 1)
    await fyers.publish_closed("1m", at(10, 2), 1)
    assert inner.closed == [("1m", at(10, 2))]
    await kite.set_ltp({"RELIANCE": 1.0})
    await fyers.set_ltp({"RELIANCE": 2.0})
    assert inner.ltp == [{"RELIANCE": 2.0}]


def test_ceil_ts():
    assert ceil_ts(at(10, 15), 15) == at(10, 15)
    assert ceil_ts(at(10, 15, 1), 15) == at(10, 30)


def test_choose_backup_follows_cards_then_news_within_the_limit():
    futures = {"AAA": "AAAFUT", "BBB": "BBBFUT", "CCC": None, "DDD": "DDDFUT"}
    focus = ["BBB", "ZZZ", "AAA", "BBB", "CCC", "DDD"]  # ZZZ: not in the universe
    assert choose_backup(["NIFTY", "VIX"], focus, futures, 100) == [
        "NIFTY", "VIX", "BBB", "AAA", "CCC", "DDD", "BBBFUT", "AAAFUT", "DDDFUT",
    ]  # fmt: skip
    assert choose_backup(["NIFTY", "VIX"], focus, futures, 5) == ["NIFTY", "VIX", "BBB", "AAA", "CCC"]
    assert choose_backup(["NIFTY"], focus, futures, 6) == ["NIFTY", "BBB", "AAA", "CCC", "DDD", "BBBFUT"]
