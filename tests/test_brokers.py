import hashlib
import json
from datetime import UTC, date, datetime

import httpx
import pytest
import respx

from app.core.clock import IST
from app.ingest.fyers import FyersRest, parse_symbol_master
from app.ingest.kite import KiteRest, KiteTokenError, parse_instruments_csv
from app.ingest.login import code_from_url
from app.ingest.reference import build_reference
from app.ingest.sessions import TokenCipher, next_6am_ist

KITE = "https://api.kite.trade"


def test_reference_universe(cfg, fixture_bytes):
    nse = parse_instruments_csv(fixture_bytes("kite_NSE.csv").decode())
    nfo = parse_instruments_csv(fixture_bytes("kite_NFO.csv").decode())
    fy = parse_symbol_master(fixture_bytes("fyers_NSE_CM.csv").decode())
    ref = build_reference(nse, nfo, fy, cfg.market_data, date(2026, 12, 14))

    # Index futures excluded; TCS and 20MICRONS have no futures in the fixture.
    assert [u["symbol"] for u in ref.universe] == ["HDFCBANK", "INFY", "RELIANCE", "SBIN"]
    by = {i["symbol"]: i for i in ref.instruments}
    assert by["RELIANCE"]["fyers_symbol"] == "NSE:RELIANCE-EQ"
    assert by["RELIANCE"]["token"] == 738561 and by["RELIANCE"]["lot_size"] == 500
    assert by["RELIANCE26DECFUT"]["instrument_type"] == "FUT"
    assert by["RELIANCE26DECFUT"]["underlying"] == "RELIANCE"
    indices = [i for i in ref.instruments if i["instrument_type"] == "INDEX"]
    assert len(indices) == 12
    assert by["NIFTY"]["token"] == 256265 and by["NIFTY"]["fyers_symbol"] == "NSE:NIFTY50-INDEX"


def test_reference_rolls_to_next_contract_after_expiry(cfg, fixture_bytes):
    nse = parse_instruments_csv(fixture_bytes("kite_NSE.csv").decode())
    nfo = parse_instruments_csv(fixture_bytes("kite_NFO.csv").decode())
    ref = build_reference(nse, nfo, {}, cfg.market_data, date(2026, 12, 30))
    assert {u["future_symbol"] for u in ref.universe if u["symbol"] == "SBIN"} == {"SBIN27JANFUT"}


@respx.mock
async def test_kite_historical_chunks_and_parses(cfg):
    def candles(request):
        return httpx.Response(200, json={"status": "success", "data": {"candles": [
            ["2026-12-11T09:15:00+0530", 100, 101, 99, 100.5, 1200],
        ]}})  # fmt: skip

    route = respx.get(f"{KITE}/instruments/historical/738561/minute").mock(side_effect=candles)
    kite = KiteRest(cfg.kite, "key", "tok")
    start = datetime(2026, 9, 1, tzinfo=IST)
    bars = await kite.historical("RELIANCE", 738561, "1m", start, datetime(2026, 12, 10, tzinfo=IST))
    assert route.call_count == 2  # 100 days at 60 days per request
    req = route.calls[0].request
    assert req.headers["Authorization"] == "token key:tok"
    assert req.url.params["from"] == "2026-09-01 00:00:00"
    assert bars[0].ts == datetime(2026, 12, 11, 3, 45, tzinfo=UTC)
    assert bars[0].volume == 1200 and bars[0].source == "kite"


@respx.mock
async def test_kite_token_exception(cfg):
    respx.get(f"{KITE}/user/profile").mock(
        return_value=httpx.Response(403, json={"status": "error", "error_type": "TokenException",
                                               "message": "Incorrect `api_key` or `access_token`."})
    )  # fmt: skip
    with pytest.raises(KiteTokenError):
        await KiteRest(cfg.kite, "key", "tok").profile()


@respx.mock
async def test_kite_session_checksum(cfg):
    route = respx.post(f"{KITE}/session/token").mock(
        return_value=httpx.Response(
            200, json={"status": "success", "data": {"access_token": "AT", "user_id": "U"}}
        )
    )
    data = await KiteRest(cfg.kite, "key").create_session("req", "secret")
    assert data["access_token"] == "AT"
    body = dict(x.split("=") for x in route.calls[0].request.content.decode().split("&"))
    assert body["checksum"] == hashlib.sha256(b"keyreqsecret").hexdigest()


def test_kite_client_cannot_place_orders():
    """HLD §12: the wrapper has no method to place, modify or cancel orders."""
    names = [n.lower() for n in dir(KiteRest) + dir(FyersRest)]
    assert not [n for n in names if any(w in n for w in ("place", "modify", "cancel", "order", "gtt"))]


@respx.mock
async def test_fyers_history_and_auth(cfg):
    respx.post(f"{cfg.fyers.api}/validate-authcode").mock(
        return_value=httpx.Response(200, json={"s": "ok", "access_token": "FT"})
    )
    hist = respx.get(f"{cfg.fyers.data}/history").mock(
        return_value=httpx.Response(200, json={"s": "ok", "candles": [[1765424700, 10, 11, 9, 10.5, 77]]})
    )
    fy = FyersRest(cfg.fyers, "ABC-100")
    assert await fy.validate_authcode("code", "sec") == "FT"
    sent = json.loads(respx.calls[0].request.content)
    assert sent["appIdHash"] == hashlib.sha256(b"ABC-100:sec").hexdigest()
    bars = await fy.history("SBIN", "NSE:SBIN-EQ", "1m", datetime(2026, 12, 10, tzinfo=IST),
                            datetime(2026, 12, 11, tzinfo=IST))  # fmt: skip
    assert hist.calls[0].request.headers["Authorization"] == "ABC-100:FT"
    assert hist.calls[0].request.url.params["resolution"] == "1"
    assert bars[0].ts == datetime.fromtimestamp(1765424700, UTC) and bars[0].source == "fyers"


def test_fyers_daily_bars_use_ist_midnight():
    from app.ingest.fyers import parse_fyers_candles

    b = parse_fyers_candles([[int(datetime(2026, 12, 11, 9, 15, tzinfo=IST).timestamp()), 1, 2, 0.5, 1.5, 9]],
                            "SBIN", "1d")[0]  # fmt: skip
    assert b.ts == datetime(2026, 12, 11, tzinfo=IST).astimezone(UTC)


def test_token_cipher_and_expiry():
    from cryptography.fernet import Fernet

    c = TokenCipher(Fernet.generate_key().decode())
    assert c.decrypt(c.encrypt("secret-token")) == "secret-token"
    assert "secret-token" not in c.encrypt("secret-token")
    assert next_6am_ist(datetime(2026, 12, 14, 8, 30, tzinfo=IST)) == datetime(2026, 12, 15, 6, 0, tzinfo=IST)
    assert next_6am_ist(datetime(2026, 12, 14, 5, 0, tzinfo=IST)) == datetime(2026, 12, 14, 6, 0, tzinfo=IST)


def test_code_from_redirect_url():
    assert code_from_url("http://127.0.0.1:8765/kite/callback?request_token=abc&action=login&status=success",
                         "request_token") == "abc"  # fmt: skip
    assert code_from_url("https://x/?s=ok&code=200&auth_code=eyJ.x&state=s", "auth_code") == "eyJ.x"
    assert code_from_url("https://x/?status=failed", "request_token") is None


@respx.mock
async def test_kite_trades_read_only(cfg):
    route = respx.get(f"{KITE}/trades").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": [{"trade_id": "1"}]})
    )
    assert await KiteRest(cfg.kite, "key", "tok").trades() == [{"trade_id": "1"}]
    assert route.calls[0].request.method == "GET"
    assert route.calls[0].request.headers["Authorization"] == "token key:tok"
