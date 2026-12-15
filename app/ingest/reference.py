"""Instrument master and daily F&O universe (HLD §5.1 "Reference", decision 5).

Universe = NSE stocks that have stock futures (index futures excluded). For each stock TradePilot keeps
its NSE equity, its current-month future (for OI) and its Fyers symbol. The configured indices (Nifty 50,
Nifty Bank, the sector indices and India VIX) are added under canonical symbols.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.core.config import MarketDataConfig


@dataclass(frozen=True)
class Reference:
    instruments: list[dict]
    universe: list[dict]


def _f(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def _i(v: str | None) -> int | None:
    f = _f(v)
    return int(f) if f is not None else None


def build_reference(
    kite_nse: list[dict[str, str]],
    kite_nfo: list[dict[str, str]],
    fyers_eq: dict[int, str],
    md: MarketDataConfig,
    today: date,
) -> Reference:
    excluded = set(md.index_underlyings)
    futures: dict[str, list[dict[str, str]]] = {}
    for r in kite_nfo:
        if r.get("instrument_type") != "FUT" or r.get("segment") != "NFO-FUT":
            continue
        name = (r.get("name") or "").strip()
        if not name or name in excluded or not r.get("expiry"):
            continue
        if date.fromisoformat(r["expiry"]) >= today:
            futures.setdefault(name, []).append(r)

    equities = {
        r["tradingsymbol"]: r
        for r in kite_nse
        if r.get("segment") == "NSE" and r.get("instrument_type") == "EQ"
    }
    indices_by_kite = {r["tradingsymbol"]: r for r in kite_nse if r.get("segment") == "INDICES"}

    instruments: list[dict] = []
    universe: list[dict] = []
    for name in sorted(futures):
        eq = equities.get(name)
        if eq is None:
            continue
        fut = min(futures[name], key=lambda r: r["expiry"])  # current-month contract
        ex_token = _i(eq.get("exchange_token"))
        instruments.append(
            {
                "symbol": name,
                "token": _i(eq["instrument_token"]),
                "exchange_token": ex_token,
                "fyers_symbol": fyers_eq.get(ex_token) if ex_token is not None else None,
                "name": (eq.get("name") or "").strip() or None,
                "instrument_type": "EQ",
                "exchange": "NSE",
                "underlying": None,
                "expiry": None,
                "tick_size": _f(eq.get("tick_size")),
                "lot_size": _i(fut.get("lot_size")),
                "fo_eligible": True,
            }
        )
        instruments.append(
            {
                "symbol": fut["tradingsymbol"],
                "token": _i(fut["instrument_token"]),
                "exchange_token": _i(fut.get("exchange_token")),
                "fyers_symbol": f"NSE:{fut['tradingsymbol']}",  # Fyers names futures like Kite
                "name": None,
                "instrument_type": "FUT",
                "exchange": "NFO",
                "underlying": name,
                "expiry": date.fromisoformat(fut["expiry"]),
                "tick_size": _f(fut.get("tick_size")),
                "lot_size": _i(fut.get("lot_size")),
                "fo_eligible": False,
            }
        )
        universe.append({"date": today, "symbol": name, "future_symbol": fut["tradingsymbol"]})

    for ix in md.indices:
        r = indices_by_kite.get(ix.kite)
        if r is None:
            continue
        instruments.append(
            {
                "symbol": ix.symbol,
                "token": _i(r["instrument_token"]),
                "exchange_token": _i(r.get("exchange_token")),
                "fyers_symbol": ix.fyers,
                "name": ix.kite,
                "instrument_type": "INDEX",
                "exchange": "NSE",
                "underlying": None,
                "expiry": None,
                "tick_size": None,
                "lot_size": None,
                "fo_eligible": False,
            }
        )
    return Reference(instruments=instruments, universe=universe)
