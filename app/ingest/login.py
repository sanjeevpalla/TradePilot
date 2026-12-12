"""Daily broker login: ``uv run python -m app.ingest.login kite|fyers`` (HLD §12, §11).

Login stays manual: the trader signs in on the broker's own page (password and TOTP are never seen or
stored by TradePilot). The broker then redirects to the app's redirect URL with a one-time code:

- If the redirect URL is http://127.0.0.1:<port>/... (recommended), this command listens there and
  captures the code automatically.
- Otherwise, paste the full URL the browser ends up on when asked.

``genkey`` prints a new TP_TOKEN_KEY for .env.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet

from app.core.clock import IST, SystemClock
from app.core.config import Settings, load_config
from app.db.session import make_engine, make_sessionmaker
from app.ingest.fyers import FyersRest
from app.ingest.kite import KiteRest
from app.ingest.sessions import SessionStore, TokenCipher

LOCAL_HOSTS = {"127.0.0.1", "localhost"}


def code_from_url(url: str, key: str) -> str | None:
    values = parse_qs(urlsplit(url.strip()).query).get(key)
    return values[0] if values else None


def wait_for_redirect(redirect_uri: str, key: str, timeout_s: float = 300) -> str | None:
    """Serve the redirect URL once on localhost and return the query parameter ``key``."""
    parts = urlsplit(redirect_uri)
    result: dict[str, str | None] = {"code": None}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if urlsplit(self.path).path != (parts.path or "/"):
                self.send_response(404)
                self.end_headers()
                return
            result["code"] = code_from_url(self.path, key)
            ok = result["code"] is not None
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Login captured. You can close this tab." if ok else "No code in the redirect."
            self.wfile.write(f"<html><body><h3>TradePilot: {msg}</h3></body></html>".encode())
            done.set()

        def log_message(self, *args):
            pass

    server = HTTPServer((parts.hostname, parts.port or 80), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    done.wait(timeout_s)
    server.shutdown()
    return result["code"]


def obtain_code(login_url: str, redirect_uri: str, key: str) -> str:
    print(f"\nOpen this URL and sign in:\n  {login_url}\n")
    webbrowser.open(login_url)
    if urlsplit(redirect_uri).hostname in LOCAL_HOSTS:
        print(f"Waiting for the redirect on {redirect_uri} ...")
        code = wait_for_redirect(redirect_uri, key)
        if code:
            return code
        print("No redirect received.")
    pasted = input("Paste the full URL your browser was redirected to: ")
    code = code_from_url(pasted, key)
    if not code:
        sys.exit(f"No '{key}' found in that URL.")
    return code


async def login(broker: str) -> None:
    settings = Settings()
    cfg = load_config(settings.config_path).config
    clock = SystemClock()
    engine = make_engine(settings.database_url)
    store = SessionStore(make_sessionmaker(engine), TokenCipher(settings.token_key.get_secret_value()))
    try:
        if broker == "kite":
            if not settings.kite_api_key or not settings.kite_api_secret.get_secret_value():
                sys.exit("Set TP_KITE_API_KEY and TP_KITE_API_SECRET in .env first.")
            kite = KiteRest(cfg.kite, settings.kite_api_key)
            try:
                code = obtain_code(kite.login_url(), settings.kite_redirect_uri, "request_token")
                data = await kite.create_session(code, settings.kite_api_secret.get_secret_value())
                token, user = data["access_token"], data.get("user_id")
                await kite.profile()  # proves the token works
            finally:
                await kite.aclose()
        else:
            if not settings.fyers_client_id or not settings.fyers_secret_key.get_secret_value():
                sys.exit("Set TP_FYERS_CLIENT_ID and TP_FYERS_SECRET_KEY in .env first.")
            fy = FyersRest(cfg.fyers, settings.fyers_client_id)
            try:
                state = secrets.token_urlsafe(16)
                code = obtain_code(
                    fy.auth_url(settings.fyers_redirect_uri, state), settings.fyers_redirect_uri, "auth_code"
                )
                token = await fy.validate_authcode(code, settings.fyers_secret_key.get_secret_value())
                user = (await fy.profile()).get("fy_id")
            finally:
                await fy.aclose()
        expires = await store.save(broker, token, user, clock.now())
        print(
            f"\n{broker} session stored for {user or 'user'}; valid until "
            f"{expires.astimezone(IST):%Y-%m-%d %H:%M} IST."
        )
    finally:
        await engine.dispose()


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.ingest.login")
    p.add_argument("broker", choices=["kite", "fyers", "genkey"])
    args = p.parse_args()
    if args.broker == "genkey":
        print(Fernet.generate_key().decode())
        return
    asyncio.run(login(args.broker))


if __name__ == "__main__":
    main()
