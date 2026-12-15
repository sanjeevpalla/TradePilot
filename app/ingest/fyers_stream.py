"""Fyers data WebSocket: the backup live feed (HLD §5.1.3 decision 15, §11).

Fyers API v3's data socket speaks a binary protocol (the official SDK's ``FyersDataSocket``, ported here
the way ``kite_stream`` ports Kite's). Every message is ``[length u16][type u8][field count u8]`` then
fields of ``[id u8][length u16][value]``; numbers are big-endian.

- Requests: 1 = authenticate (``client_id:access_token``), 12 = full mode on a channel, 4 = subscribe
  topics, 3 = acknowledge; a 3-byte ping every 10 s keeps the socket open.
- Topics: ``sf|nse_cm|<exchange token>`` for stocks, ``sf|nse_fo|...`` for futures, ``if|nse_cm|<index
  name>`` for indices. Fyers' ``symbol-token`` API turns Fyers symbols into the token part.
- Data (response type 6): per topic, a snapshot (83) with the field values, multiplier, precision and
  names, then updates (85) that repeat the fields with -2^31 for "unchanged". Prices are integers:
  divide by ``10 ** precision * multiplier``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from app.core.config import FyersConfig
from app.ingest.fyers import FyersError, FyersTokenError
from app.ingest.kite_stream import Tick

log = logging.getLogger(__name__)

SOURCE = "TradePilot"
CHANNEL = 11
SUBSCRIBE_CHUNK = 1500
PING = bytes([0, 1, 11])
PING_EVERY_S = 10
NONE = -(2**31)  # "no value" / "unchanged"

# Field order of a stock / future topic and of an index topic (the SDK's map.json).
SCRIP_FIELDS = (
    "ltp", "vol_traded_today", "last_traded_time", "exch_feed_time", "bid_size", "ask_size", "bid_price",
    "ask_price", "last_traded_qty", "tot_buy_qty", "tot_sell_qty", "avg_trade_price", "OI", "low_price",
    "high_price", "Yhigh", "Ylow", "lower_ckt", "upper_ckt", "open_price", "prev_close_price",
)  # fmt: skip
INDEX_FIELDS = ("ltp", "prev_close_price", "exch_feed_time", "high_price", "low_price", "open_price")
SEGMENTS = {"1010": "nse_cm", "1011": "nse_fo"}

# Custom message codes (response type 51)
SYMBOL_LIMIT_CODE = 51001


class FyersStreamError(FyersError):
    """The socket refused authentication, a subscription or the symbol count."""


# -- requests ---------------------------------------------------------------------------------------


def _field(fid: int, value: bytes) -> bytes:
    return bytes([fid]) + struct.pack(">H", len(value)) + value


def auth_msg(token: str) -> bytes:
    """``token`` is ``client_id:access_token``."""
    body = bytes([1, 4]) + _field(1, token.encode()) + _field(2, b"P") + _field(3, b"\x01")
    body += _field(4, SOURCE.encode())
    return struct.pack(">H", len(body)) + body


def full_mode_msg(channel: int = CHANNEL) -> bytes:
    # The SDK sends a zero length for mode changes; the server reads the fields.
    return (
        struct.pack(">H", 0) + bytes([12, 2]) + _field(1, struct.pack(">Q", 1 << channel)) + _field(2, b"F")
    )


def subscribe_msg(topics: Sequence[str], channel: int = CHANNEL, unsubscribe: bool = False) -> bytes:
    scrips = struct.pack(">H", len(topics)) + b"".join(bytes([len(t)]) + t.encode("ascii") for t in topics)
    body = bytes([5 if unsubscribe else 4, 2]) + _field(1, scrips) + _field(2, bytes([channel]))
    return struct.pack(">H", len(body)) + body


def ack_msg(message_number: int) -> bytes:
    body = bytes([3, 1]) + _field(1, struct.pack(">I", message_number))
    return struct.pack(">H", len(body)) + body


# -- responses --------------------------------------------------------------------------------------


@dataclass
class _Topic:
    name: str
    fields: tuple[str, ...]
    values: dict[str, int] = field(default_factory=dict)
    div: float = 100.0


@dataclass
class Decoder:
    """Turns socket messages into ticks for ``tokens`` (topic name -> our instrument token).

    Keeps each topic's last values (updates carry only what changed) and the acknowledgement count the
    server asked for at authentication."""

    tokens: dict[str, int]
    topics: dict[int, _Topic] = field(default_factory=dict)
    ack_every: int = 0
    _since_ack: int = 0
    authed: bool | None = None
    subscribed: bool | None = None
    refusal: str = ""  # the server's text when it refused a subscription
    errors: list[tuple[int, str]] = field(default_factory=list)

    def feed(self, data: bytes) -> tuple[list[Tick], bytes | None]:
        """(ticks, a reply to send or None)."""
        if len(data) < 4:
            return [], None
        kind = data[2]
        if kind == 1:
            self._auth(data)
        elif kind == 4:
            self.subscribed = _ok(data)
            if not self.subscribed:
                self.refusal = _fields(data).get(1, b"").decode("utf-8", "replace")
        elif kind == 6:
            return self._data(data)
        elif kind == 51:
            self.errors.append(_custom(data))
        return [], None

    def _auth(self, data: bytes) -> None:
        fields = _fields(data)
        self.authed = fields.get(1) == b"K"
        if 2 in fields and len(fields[2]) == 4:
            self.ack_every = struct.unpack(">I", fields[2])[0]

    def _data(self, data: bytes) -> tuple[list[Tick], bytes | None]:
        reply = None
        if self.ack_every > 0:
            self._since_ack += 1
            if self._since_ack >= self.ack_every:
                self._since_ack = 0
                reply = ack_msg(struct.unpack_from(">I", data, 3)[0])
        count = struct.unpack_from(">H", data, 7)[0]
        off, ticks = 9, []
        for _ in range(count):
            if off >= len(data):
                break
            kind = data[off]
            topic_id = struct.unpack_from(">H", data, off + 1)[0]
            off += 3
            if kind == 83:  # snapshot
                n = data[off]
                name = data[off + 1 : off + 1 + n].decode("utf-8", "replace")
                off += 1 + n
                fields = INDEX_FIELDS if name.startswith("if|") else SCRIP_FIELDS
                cnt = data[off]
                vals = struct.unpack_from(f">{cnt}i", data, off + 1)
                off += 1 + 4 * cnt + 2
                multiplier = struct.unpack_from(">H", data, off)[0]
                precision = data[off + 2]
                off += 3
                for _ in range(3):  # exchange, exchange token, symbol
                    off += 1 + data[off]
                t = _Topic(name, fields, div=(10**precision) * (multiplier or 1))
                t.values = {f: v for f, v in zip(fields, vals, strict=False) if v != NONE}
                self.topics[topic_id] = t
                tick = self._tick(t)
            elif kind == 85:  # update
                cnt = data[off]
                vals = struct.unpack_from(f">{cnt}i", data, off + 1)
                off += 1 + 4 * cnt
                t = self.topics.get(topic_id)
                if t is None:
                    continue
                changed = False
                for f, v in zip(t.fields, vals, strict=False):
                    if v != NONE and t.values.get(f) != v:
                        t.values[f] = v
                        changed = True
                tick = self._tick(t) if changed else None
            elif kind == 76:  # lite mode: ltp only
                v = struct.unpack_from(">i", data, off)[0]
                off += 4
                t = self.topics.get(topic_id)
                if t is None or v == NONE:
                    continue
                t.values["ltp"] = v
                tick = self._tick(t)
            else:
                break  # unknown layout: the rest of the message cannot be read
            if tick is not None:
                ticks.append(tick)
        return ticks, reply

    def _tick(self, t: _Topic) -> Tick | None:
        token = self.tokens.get(t.name)
        v = t.values
        if token is None or "ltp" not in v:
            return None
        ts = v.get("exch_feed_time") or v.get("last_traded_time")
        bid, ask = v.get("bid_price"), v.get("ask_price")
        return Tick(
            token=token,
            ltp=v["ltp"] / t.div,
            cum_volume=v.get("vol_traded_today") if t.fields is SCRIP_FIELDS else None,
            oi=v.get("OI") or None,
            ts=datetime.fromtimestamp(ts, UTC) if ts and ts > 0 else None,
            bid=bid / t.div if bid and bid > 0 else None,
            ask=ask / t.div if ask and ask > 0 else None,
        )


def _fields(data: bytes) -> dict[int, bytes]:
    out, off = {}, 4
    for _ in range(data[3]):
        if off + 3 > len(data):
            break
        fid = data[off]
        n = struct.unpack_from(">H", data, off + 1)[0]
        out[fid] = data[off + 3 : off + 3 + n]
        off += 3 + n
    return out


def _ok(data: bytes) -> bool:
    return _fields(data).get(1, b"")[:1] == b"K"


def _custom(data: bytes) -> tuple[int, str]:
    f = _fields(data)
    code = struct.unpack(">i", f[1])[0] if len(f.get(1, b"")) == 4 else 0
    return code, f.get(2, b"").decode("utf-8", "replace")


# -- topics -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FyersInstrument:
    token: int  # our (Kite) instrument token, what the market-data service keys ticks by
    fyers: str  # Fyers symbol: NSE:RELIANCE-EQ, NSE:RELIANCE26DECFUT, NSE:NIFTY50-INDEX
    name: str | None = None  # the exchange's index name (an index's topic), e.g. "NIFTY 50"


async def resolve_topics(
    cfg: FyersConfig, client_id: str, access_token: str, instruments: Sequence[FyersInstrument],
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, int], list[str]]:  # fmt: skip
    """({topic: token}, Fyers symbols Fyers did not recognise)."""
    by_symbol = {i.fyers: i for i in instruments}
    topics: dict[str, int] = {}
    invalid: list[str] = []
    headers = {"Authorization": f"{client_id}:{access_token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=30, transport=transport) as c:
        index_names: dict[str, str] = {}
        if any(i.fyers.endswith("-INDEX") for i in instruments):
            with contextlib.suppress(httpx.HTTPError, ValueError):
                r = await c.get(cfg.index_hsm_map)
                r.raise_for_status()
                index_names = r.json()
        symbols = list(by_symbol)
        for a in range(0, len(symbols), 500):
            try:
                r = await c.post(
                    f"{cfg.data}/symbol-token", headers=headers, json={"symbols": symbols[a : a + 500]}
                )
                body = r.json()
            except (httpx.HTTPError, ValueError) as e:
                raise FyersError(f"symbol-token: {type(e).__name__}: {e}") from e
            if r.status_code == 401 or body.get("s") != "ok":
                msg = body.get("message") or f"HTTP {r.status_code}"
                cls = FyersTokenError if r.status_code == 401 or "token" in msg.lower() else FyersError
                raise cls(f"symbol-token: {msg}", r.status_code, body.get("code"))
            invalid += list(body.get("invalidSymbol") or [])
            for sym, fytoken in (body.get("validSymbol") or {}).items():
                inst = by_symbol.get(sym)
                seg = SEGMENTS.get(str(fytoken)[:4])
                if inst is None or seg is None:
                    continue
                if sym.endswith("-INDEX"):
                    name = index_names.get(sym) or inst.name
                    if name:
                        topics[f"if|{seg}|{name}"] = inst.token
                else:
                    topics[f"sf|{seg}|{str(fytoken)[10:]}"] = inst.token
    return topics, invalid


# -- stream -----------------------------------------------------------------------------------------


async def stream_ticks(
    ws_url: str, client_id: str, access_token: str, topics: Callable[[], dict[str, int]],
    silence_timeout_s: float = 20,
) -> AsyncIterator[list[Tick]]:  # fmt: skip
    """One connection: yields tick batches until the socket closes or goes silent (the caller reconnects).

    ``topics()`` is what to stream ({topic: instrument token}); it is read about once a second and the
    subscription follows it, dropped topics first, so the plan's symbol limit is never crossed.
    Raises ``FyersTokenError`` when authentication is refused and ``FyersStreamError`` when the server
    refuses a subscription (for example over the plan's symbol limit)."""
    dec = Decoder({})
    subscribed: set[str] = set()
    try:
        async with connect(ws_url, ping_interval=None, max_size=2**22, open_timeout=20) as ws:

            async def pinger() -> None:
                while True:
                    await asyncio.sleep(PING_EVERY_S)
                    await ws.send(PING)

            async def follow() -> None:
                want = topics()
                drop = sorted(subscribed - set(want))
                add = [t for t in want if t not in subscribed]
                if drop:
                    await ws.send(subscribe_msg(drop, unsubscribe=True))
                for a in range(0, len(add), SUBSCRIBE_CHUNK):
                    await ws.send(subscribe_msg(add[a : a + SUBSCRIBE_CHUNK]))
                if drop or add:
                    subscribed.difference_update(drop)
                    subscribed.update(add)
                    dec.tokens = dict(want)
                    extra = {"instruments": len(subscribed), "added": len(add), "dropped": len(drop)}
                    log.info("fyers stream subscription", extra=extra)

            ping = asyncio.create_task(pinger())
            try:
                await ws.send(auth_msg(f"{client_id}:{access_token}"))
                await ws.send(full_mode_msg())
                await follow()
                loop = asyncio.get_running_loop()
                last_msg = followed = loop.time()
                while True:
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=1)
                    except TimeoutError:
                        msg = None
                    now = loop.time()
                    if now - followed >= 1:
                        followed = now
                        await follow()
                    if msg is None:
                        if now - last_msg > silence_timeout_s:
                            log.warning(
                                "fyers stream silent; reconnecting", extra={"silence_s": silence_timeout_s}
                            )
                            return
                        continue
                    last_msg = now
                    if not isinstance(msg, bytes):
                        continue
                    ticks, reply = dec.feed(msg)
                    if reply is not None:
                        await ws.send(reply)
                    if dec.authed is False:
                        raise FyersTokenError("Fyers socket refused the access token")
                    while dec.errors:
                        code, text = dec.errors.pop(0)
                        if code == SYMBOL_LIMIT_CODE:
                            raise FyersStreamError(f"Fyers socket: {text or code}", code=code)
                        log.warning("fyers stream message", extra={"code": code, "detail": text[:200]})
                    if dec.subscribed is False:
                        raise FyersStreamError(f"Fyers socket refused the subscription: {dec.refusal}")
                    if ticks:
                        yield ticks
            finally:
                ping.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ping
    except ConnectionClosed as e:
        log.warning("fyers stream closed", extra={"code": e.rcvd.code if e.rcvd else None})


__all__ = [
    "Decoder", "FyersInstrument", "FyersStreamError", "auth_msg", "full_mode_msg", "resolve_topics",
    "stream_ticks", "subscribe_msg",
]  # fmt: skip
