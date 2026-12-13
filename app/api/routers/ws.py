"""Live card updates for the dashboard (HLD §9.1): ``/ws/cards`` streams ``cards.events``.

Same sign-in as the REST API (the session cookie). Each message is JSON:
``{"type": "new" | "status", "card_id", "symbol", "status", "price"?, "ts"?}``; ``{"type": "ping"}`` every
4 s keeps proxies from closing an idle socket. The dashboard refetches the card on each message.
"""

from __future__ import annotations

import contextlib
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.auth import COOKIE, verify
from app.delivery.deliver import CARD_EVENTS

log = logging.getLogger("app.api")
router = APIRouter()

PING_MS = 4_000  # under the Redis client socket timeout


@router.websocket("/ws/cards")
async def cards_ws(ws: WebSocket) -> None:
    st = ws.app.state.tp
    if not verify(ws.cookies.get(COOKIE), st.settings.api_secret.get_secret_value()):
        await ws.close(code=4401)
        return
    try:  # start after the newest event now: none is missed between reads, none replayed
        top = await st.redis.xrevrange(CARD_EVENTS, count=1)
        last = top[0][0] if top else "0-0"
    except Exception:
        await ws.close(code=1011)
        return
    await ws.accept()
    try:
        while True:
            res = await st.redis.xread({CARD_EVENTS: last}, block=PING_MS, count=100)
            if not res:
                await ws.send_json({"type": "ping"})
                continue
            for _, entries in res:
                for mid, fields in entries:
                    last = mid
                    msg: dict = dict(fields)
                    if msg.get("card_id"):
                        msg["card_id"] = int(msg["card_id"])
                    if msg.get("price"):
                        msg["price"] = float(msg["price"])
                    await ws.send_json(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception:
        log.exception("cards websocket failed")
        with contextlib.suppress(Exception):
            await ws.close(code=1011)
