"""Clock drift check (HLD §11): one SNTP query (RFC 4330), offset of the local clock in seconds."""

from __future__ import annotations

import asyncio
import struct
import time

NTP_EPOCH = 2_208_988_800  # seconds from 1900-01-01 to 1970-01-01


def _ts(data: bytes, at: int) -> float:
    sec, frac = struct.unpack("!II", data[at : at + 8])
    return sec - NTP_EPOCH + frac / 2**32


def offset_from(packet: bytes, t1: float, t4: float) -> float:
    """Clock offset (server minus local) from a server reply and the local send / receive times."""
    t2, t3 = _ts(packet, 32), _ts(packet, 40)
    return ((t2 - t1) + (t3 - t4)) / 2


class _Proto(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.reply: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr) -> None:
        if not self.reply.done():
            self.reply.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.reply.done():
            self.reply.set_exception(exc)


async def clock_offset(server: str, timeout_s: float = 3.0) -> float:
    """Seconds the local clock is behind (positive) or ahead (negative) of ``server``; raises on failure."""
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(_Proto, remote_addr=(server, 123))
    try:
        request = b"\x1b" + 47 * b"\0"  # LI 0, version 3, mode 3 (client)
        t1 = time.time()
        transport.sendto(request)
        data = await asyncio.wait_for(proto.reply, timeout_s)
        t4 = time.time()
        if len(data) < 48:
            raise ValueError("short NTP reply")
        return offset_from(data, t1, t4)
    finally:
        transport.close()


__all__ = ["clock_offset", "offset_from"]
