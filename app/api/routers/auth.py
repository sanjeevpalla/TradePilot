from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.auth import COOKIE, check_password, sign, verify
from app.api.deps import AppState, state
from app.api.schemas import LoginRequest, Me

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=Me)
async def login(body: LoginRequest, response: Response, st: AppState = Depends(state)) -> Me:
    s = st.settings
    password, secret = s.dashboard_password.get_secret_value(), s.api_secret.get_secret_value()
    if not password or not secret:
        raise HTTPException(503, "Set TP_DASHBOARD_PASSWORD and TP_API_SECRET in .env")
    if st.throttle.blocked():
        raise HTTPException(429, "Too many failed sign-ins; wait 5 minutes")
    if not check_password(body.password, password):
        st.throttle.failed()
        raise HTTPException(401, "Wrong password")
    expiry = int(time.time()) + s.session_hours * 3600
    response.set_cookie(
        COOKIE,
        sign(expiry, secret),
        max_age=s.session_hours * 3600,
        httponly=True,
        secure=s.cookie_secure,
        samesite="strict",
        path="/",
    )
    return Me(authenticated=True)


@router.post("/logout", response_model=Me)
async def logout(response: Response) -> Me:
    response.delete_cookie(COOKIE, path="/")
    return Me(authenticated=False)


@router.get("/me", response_model=Me)
async def me(request: Request, st: AppState = Depends(state)) -> Me:
    return Me(authenticated=verify(request.cookies.get(COOKIE), st.settings.api_secret.get_secret_value()))
