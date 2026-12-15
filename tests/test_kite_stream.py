import struct
from datetime import UTC, datetime

from app.ingest.kite_stream import parse_frame, parse_packet

TS = datetime(2026, 12, 14, 4, 0, 5, tzinfo=UTC)  # 09:30:05 IST


def full_equity(token=738561, ltp=1234.55, vol=1_000_000, oi=0, exch=TS, ltt=TS) -> bytes:
    head = struct.pack(
        ">IIIIIIIIIIIIIIII",
        token, round(ltp * 100), 10, round(ltp * 100), vol, 5, 6,
        round(ltp * 100), round(ltp * 100), round(ltp * 100), round(ltp * 100),
        int(ltt.timestamp()), oi, oi, oi, int(exch.timestamp()),
    )  # fmt: skip
    return head + b"\x00" * (184 - len(head))  # market depth, ignored


def full_index(token=256265, ltp=24123.45, exch=TS) -> bytes:
    return struct.pack(">IIIIIIII", token, round(ltp * 100), 1, 2, 3, 4, 5, int(exch.timestamp()))


def frame(*packets: bytes) -> bytes:
    out = struct.pack(">H", len(packets))
    for p in packets:
        out += struct.pack(">H", len(p)) + p
    return out


def test_full_equity_packet():
    t = parse_packet(full_equity(oi=12_345))
    assert (t.token, t.ltp, t.cum_volume, t.oi, t.ts) == (738561, 1234.55, 1_000_000, 12_345, TS)


def test_full_index_packet():
    t = parse_packet(full_index())
    assert (t.token, t.ltp, t.cum_volume, t.oi, t.ts) == (256265, 24123.45, None, None, TS)


def test_ltp_packet_has_no_timestamp():
    t = parse_packet(struct.pack(">II", 1, 10050))
    assert (t.ltp, t.ts) == (100.5, None)


def test_exchange_time_falls_back_to_last_trade_time():
    t = parse_packet(full_equity(exch=datetime.fromtimestamp(0, UTC)))
    assert t.ts == TS


def test_frame_with_mixed_packets_and_heartbeat():
    ticks = parse_frame(frame(full_equity(), full_index(), struct.pack(">II", 7, 100)))
    assert [t.token for t in ticks] == [738561, 256265, 7]
    assert parse_frame(b"\x00") == []  # heartbeat


def with_depth(packet: bytes, bids: list[float], asks: list[float]) -> bytes:
    """Market depth from byte 64: 5 bids then 5 asks of (quantity, price in paise, orders, padding)."""
    depth = b""
    for side in (bids, asks):
        for i in range(5):
            px = side[i] if i < len(side) else 0.0
            depth += struct.pack(">IIHH", 100 if px else 0, round(px * 100), 3 if px else 0, 0)
    return packet[:64] + depth


def test_full_packet_best_bid_and_ask():
    t = parse_packet(with_depth(full_equity(), [1234.50, 1234.45], [1234.60, 1234.65]))
    assert (t.bid, t.ask) == (1234.50, 1234.60)
    empty = parse_packet(with_depth(full_equity(), [1234.50], []))  # at the upper circuit: no sellers
    assert (empty.bid, empty.ask) == (1234.50, None)
    assert parse_packet(full_equity()).bid is None  # no depth
