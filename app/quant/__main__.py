"""Print a stock's indicators bar by bar, to compare with a TradingView chart (Spec v2 §8.1 release rule:
within ±0.5% on the same candles).

    uv run python -m app.quant RELIANCE                       # the last 6 closed 5-minute bars
    uv run python -m app.quant NIFTY --at "2026-12-14 11:00" --bars 12

On TradingView use the NSE symbol, the 5-minute chart, regular session, and the built-in EMA (9, 21),
RSI (14), ATR (14, RMA), DMI (14, 14) and VWAP (session, hlc3). Values use the same stored, split-adjusted
candles as the pipeline, over the same window (22 sessions); a difference points at different candles.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np

from app.core.config import Settings, load_config
from app.db.repos import market as market_repo
from app.db.session import make_engine, make_sessionmaker
from app.quant import indicators as ind
from app.quant.service import BARS_PER_DAY


def table(bars, tz: ZoneInfo, last: int) -> list[str]:
    h, lo, c, v = ([getattr(b, k) for b in bars] for k in ("h", "l", "c", "volume"))
    e9, e21, r, a = ind.ema(c, 9), ind.ema(c, 21), ind.rsi(c, 14), ind.atr(h, lo, c, 14)
    plus, minus, adx = ind.dmi(h, lo, c, 14)
    days = [b.ts.astimezone(tz).date() for b in bars]
    vw = np.full(len(bars), np.nan)
    start = 0
    for i in range(1, len(bars) + 1):
        if i == len(bars) or days[i] != days[start]:
            vw[start:i] = ind.vwap(h[start:i], lo[start:i], c[start:i], v[start:i])
            start = i
    head = f"{'bar (IST)':16} {'close':>10} {'EMA9':>10} {'EMA21':>10} {'RSI14':>7} {'ATR14':>8} " \
           f"{'ADX':>6} {'+DI':>6} {'-DI':>6} {'VWAP':>10}"  # fmt: skip
    rows = [head]
    for i in range(max(0, len(bars) - last), len(bars)):
        rows.append(
            f"{bars[i].ts.astimezone(tz):%Y-%m-%d %H:%M} {c[i]:10.2f} {e9[i]:10.2f} {e21[i]:10.2f} "
            f"{r[i]:7.2f} {a[i]:8.2f} {adx[i]:6.2f} {plus[i]:6.2f} {minus[i]:6.2f} {vw[i]:10.2f}"
        )
    return rows


async def main(symbol: str, at: str | None, last: int) -> None:
    settings = Settings()
    cfg = load_config(settings.config_path).config
    tz = ZoneInfo(cfg.timezone)
    t = datetime.fromisoformat(at).replace(tzinfo=tz) if at else datetime.now(tz)
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as s:
            n = BARS_PER_DAY * (cfg.quant.rvol_days + 2)
            bars = await market_repo.candles_as_of(s, symbol.upper(), "5m", t, n, 0)
    finally:
        await engine.dispose()
    if not bars:
        print(f"no 5-minute candles for {symbol.upper()} before {t:%Y-%m-%d %H:%M}")
        return
    print(f"{symbol.upper()} 5m, {len(bars)} bars from {bars[0].ts.astimezone(tz):%Y-%m-%d %H:%M}")
    print("\n".join(table(bars, tz, last)))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("symbol")
    p.add_argument("--at", help="IST time, e.g. '2026-12-14 11:00' (default: now)")
    p.add_argument("--bars", type=int, default=6)
    a = p.parse_args()
    asyncio.run(main(a.symbol, a.at, a.bars))
