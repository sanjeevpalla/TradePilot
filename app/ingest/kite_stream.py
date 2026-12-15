"""Kite WebSocket market-data stream (HLD §5.1 "Market data", §11).

Binary frames follow Kite's ticker protocol (same layout as the official SDK's parser): a frame holds
a 2-byte packet count, then for each packet a 2-byte length and the packet. Packet length gives its
type: 8 = LTP, 28 / 32 = index quote / full, 44 / 184 = quote / full. All fields are big-endian
unsigned 32-bit ints; prices are paise (divide by 100) for NSE and NFO. 1-byte frames are heartbeats.
"""

from __future__ import annotations

import asyncio
import json
import logging
import struct
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

log = logging.getLogger(__name__)

SEGMENT_INDICES = 9
_U32 = struct.Struct(">I")
_U16 = struct.Struct(">H")


@dataclass(frozen=True)
class Tick:
    token: int
    ltp: float
    cum_volume: int | None  # day volume so far; None for indices
    oi: int | None
    ts: datetime | None  # exchange timestamp (UTC); None in LTP / quote mode
    bid: float | None = None  # best bid and ask (full mode's market depth); None when a side is empty
    ask: float | None = None


def _u32(b: bytes, i: int) -> int:
    return _U32.unpack_from(b, i)[0]


def _epoch(v: int) -> datetime | None:
    return datetime.fromtimestamp(v, UTC) if v > 0 else None


def parse_packet(p: bytes) -> Tick | None:
    n = len(p)
    if n < 8:
        return None
    token = _u32(p, 0)
    div = 100.0  # NSE / NFO / indices (CDS and BCD use other divisors; not subscribed)
    ltp = _u32(p, 4) / div
    if n == 8:
        return Tick(token, ltp, None, None, None)
    if n in (28, 32):  # index
        return Tick(token, ltp, None, None, _epoch(_u32(p, 28)) if n == 32 else None)
    if n in (44, 184):
        vol = _u32(p, 16)
        if n == 44:
            return Tick(token, ltp, vol, None, None)
        exch_ts = _epoch(_u32(p, 60)) or _epoch(_u32(p, 44))  # exchange time, else last trade time
        # Market depth from byte 64: 5 bids then 5 asks of (quantity u32, price u32, orders u16, pad u16)
        bid, ask = _u32(p, 68) / div, _u32(p, 128) / div
        return Tick(token, ltp, vol, _u32(p, 48), exch_ts, bid or None, ask or None)
    return None


def parse_frame(frame: bytes) -> list[Tick]:
    if len(frame) < 2:
        return []  # heartbeat
    count = _U16.unpack_from(frame, 0)[0]
    ticks, j = [], 2
    for _ in range(count):
        if j + 2 > len(frame):
            break
        length = _U16.unpack_from(frame, j)[0]
        t = parse_packet(frame[j + 2 : j + 2 + length])
        if t is not None:
            ticks.append(t)
        j += 2 + length
    return ticks


class KiteAuthError(Exception):
    """WebSocket handshake refused (HTTP 403): the access token is invalid or expired."""


async def stream_ticks(
    ws_url: str, api_key: str, access_token: str, tokens: Sequence[int], silence_timeout_s: float = 10
) -> AsyncIterator[list[Tick]]:
    """One connection: yields tick batches until the socket closes or goes silent.

    Kite sends a heartbeat every second, so ``silence_timeout_s`` without any frame means a dead link.
    Reconnecting is the caller's job.
    """
    url = f"{ws_url}?api_key={api_key}&access_token={access_token}"
    try:
        async with connect(url, ping_interval=20, max_size=2**22, open_timeout=20) as ws:
            await ws.send(json.dumps({"a": "subscribe", "v": list(tokens)}))
            await ws.send(json.dumps({"a": "mode", "v": ["full", list(tokens)]}))
            log.info("kite stream subscribed", extra={"instruments": len(tokens)})
            while True:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=silence_timeout_s)
                except TimeoutError:
                    log.warning("kite stream silent; reconnecting", extra={"silence_s": silence_timeout_s})
                    return
                if isinstance(msg, bytes):
                    ticks = parse_frame(msg)
                    if ticks:
                        yield ticks
                else:
                    _log_text(msg)
    except InvalidStatus as e:
        if e.response.status_code == 403:
            raise KiteAuthError("Kite WebSocket refused the access token (HTTP 403)") from e
        raise
    except ConnectionClosed as e:
        log.warning("kite stream closed", extra={"code": e.rcvd.code if e.rcvd else None})


def _log_text(msg: str) -> None:
    try:
        data = json.loads(msg)
    except ValueError:
        return
    if data.get("type") == "error":
        log.error("kite stream error message", extra={"detail": data.get("data")})
