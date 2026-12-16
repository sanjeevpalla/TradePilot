"""Daily broker login from the dashboard (HLD §11, §12).

The trader clicks Log in, signs in on the broker's own page, and the broker redirects back to the callback.
The callback cannot rely on the session cookie (SameSite=Strict cookies are not sent on a redirect from
another site), so it is open and protected instead by the single-use state that only a signed-in dashboard
can create.
"""

from __future__ import annotations

import logging
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.api.deps import AppState, require_user, state
from app.api.schemas import BrokerCheckOut, BrokerLoginStart
from app.ingest import service as ingest

log = logging.getLogger(__name__)
router = APIRouter(prefix="/broker", tags=["broker"])

Broker = Literal["kite", "fyers"]


@router.post("/{broker}/login", response_model=BrokerLoginStart, dependencies=[Depends(require_user)])
async def start_login(broker: Broker, st: AppState = Depends(state)) -> BrokerLoginStart:
    try:
        url = await ingest.start_broker_login(st.redis, st.settings, st.cfg, broker)
    except ingest.BrokerLoginError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return BrokerLoginStart(url=url)


@router.post("/{broker}/check", response_model=BrokerCheckOut, dependencies=[Depends(require_user)])
async def check_token(broker: Broker, st: AppState = Depends(state)) -> BrokerCheckOut:
    """Ask the broker now whether the stored token still works (the worker also checks every few min)."""
    r = await ingest.check_broker_token(st.sessions, st.settings, st.cfg, broker, st.clock.now())
    return BrokerCheckOut(broker=r.broker, status=r.status, detail=r.detail)


@router.get("/{broker}/callback", include_in_schema=False)
async def callback(broker: Broker, request: Request, st: AppState = Depends(state)) -> RedirectResponse:
    back = {"broker": broker}
    try:
        r = await ingest.finish_broker_login(
            st.redis, st.settings, st.cfg, st.sessions, broker, dict(request.query_params), st.clock.now()
        )
        back |= {"login": "ok", "user": r.user_id or ""}
        if r.early:
            back["early"] = "1"
        log.info("broker login stored", extra={"broker": broker, "user": r.user_id, "early": r.early})
    except Exception as e:  # any failure goes back to the dashboard as a message, never a stack trace
        detail = str(e) if isinstance(e, ingest.BrokerLoginError) else f"{broker} rejected the login: {e}"
        log.warning("broker login failed", extra={"broker": broker, "error": detail})
        back |= {"login": "error", "detail": detail[:300]}
    return RedirectResponse(f"/system?{urlencode(back)}", status_code=303)
