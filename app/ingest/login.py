"""Daily broker login: ``uv run python -m app.ingest.login kite|fyers`` (HLD §12, §11).

The usual way to log in is the dashboard's Log in button (System page). This command is the fallback when
the dashboard is not running. The trader signs in on the broker's own page (password and TOTP are never
seen or stored by TradePilot); the broker redirects with a one-time code:

- If the redirect URL is on 127.0.0.1 and its port is free, this command listens there and captures it.
- Otherwise, paste the full URL the browser ends up on when asked.

``genkey`` prints a new TP_TOKEN_KEY for .env.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet

from app.core.clock import IST, SystemClock
from app.core.config import Settings, load_config
from app.db.session import make_engine, make_sessionmaker
from app.ingest.broker_login import (
    CODE_PARAM,
    BrokerLoginError,
    early_login_note,
    exchange,
    login_url,
    missing_settings,
)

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
        try:
            print(f"Waiting for the redirect on {redirect_uri} ...")
            code = wait_for_redirect(redirect_uri, key)
            if code:
                return code
            print("No redirect received.")
        except OSError:
            # The port is taken, normally by the dashboard; it will refuse this login (no state), but the
            # browser's address bar still holds the code.
            print("The redirect port is in use (dashboard running?). Prefer the dashboard's Log in button.")
    pasted = input("Paste the full URL your browser was redirected to: ")
    code = code_from_url(pasted, key)
    if not code:
        sys.exit(f"No '{key}' found in that URL.")
    return code


async def login(broker: str) -> None:
    settings = Settings()
    cfg = load_config(settings.config_path).config
    missing = missing_settings(settings, broker)
    if missing:
        sys.exit(f"Set {', '.join(missing)} in .env first.")
    redirect = settings.kite_redirect_uri if broker == "kite" else settings.fyers_redirect_uri
    code = obtain_code(login_url(settings, cfg, broker), redirect, CODE_PARAM[broker])
    engine = make_engine(settings.database_url)
    try:
        r = await exchange(settings, cfg, make_sessionmaker(engine), broker, code, SystemClock().now())
    except BrokerLoginError as e:
        sys.exit(str(e))
    finally:
        await engine.dispose()
    print(
        f"\n{broker} session stored for {r.user_id or 'user'}; valid until "
        f"{r.expires_at.astimezone(IST):%Y-%m-%d %H:%M} IST."
    )
    if r.early:
        print(f"\nWarning: {early_login_note(cfg)}")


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
