"""History backfill (HLD §5.1.5): ``uv run python -m app.ingest.backfill [options]``.

Fetches 1-minute candles for the universe stocks and indices, derives 5 / 15-minute candles with the same
resampling as the live stream, and stores daily candles. Resumable: by default each symbol starts after its
last stored 1-minute candle. Fyers is the default (bulk, free); Kite is the cross-check and also covers
futures (with OI). Existing candles are never overwritten.

Examples:
  backfill --days 1095                 # 3 years from Fyers, universe + indices
  backfill --source kite --days 30 --symbols RELIANCE,INFY
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, time, timedelta

from app.core.clock import IST, SystemClock
from app.core.config import AppConfig, Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import market as market_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest.candles import INTERVAL_MINUTES, Bar, resample
from app.ingest.fyers import FyersError, FyersRest, FyersTokenError
from app.ingest.kite import KiteError, KiteRest, KiteTokenError
from app.ingest.market_data import refresh_reference
from app.ingest.sessions import SessionStore, TokenCipher

log = logging.getLogger("app.ingest.backfill")


def derive(bars_1m: list[Bar], cfg: AppConfig) -> list[Bar]:
    o, c = cfg.session.market_open, cfg.session.market_close
    bars = [b for b in bars_1m if o <= b.ts.astimezone(IST).time() < c]
    out = list(bars)
    for iv in INTERVAL_MINUTES:
        if iv != "1m":
            out += resample(bars, iv)
    return out


async def backfill(args: argparse.Namespace) -> None:
    settings = Settings()
    setup_logging(settings.log_level)
    cfg = load_config(settings.config_path).config
    clock = SystemClock()
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    store = SessionStore(sessions, TokenCipher(settings.token_key.get_secret_value()))
    now = clock.now()
    today = now.astimezone(IST).date()
    end = datetime.combine(today, time(0), tzinfo=IST) - timedelta(seconds=1)  # up to yesterday's close
    start_default = datetime.combine(today - timedelta(days=args.days), time(0), tzinfo=IST)

    kite_sess = await store.load("kite", now)
    kite = KiteRest(cfg.kite, settings.kite_api_key, kite_sess.access_token if kite_sess else None)
    fy = None
    if args.source == "fyers":
        fy_sess = await store.load("fyers", now)
        if fy_sess is None:
            raise SystemExit("No Fyers session. Run: uv run python -m app.ingest.login fyers")
        fy = FyersRest(cfg.fyers, settings.fyers_client_id, fy_sess.access_token)
    elif kite_sess is None:
        raise SystemExit("No Kite session. Run: uv run python -m app.ingest.login kite")

    try:
        async with sessions() as s:
            uni = await market_repo.universe_as_of(s, today)
        if not uni:
            await refresh_reference(sessions, kite, cfg, today)
        async with sessions() as s:
            uni = await market_repo.universe_as_of(s, today)
            names = [u.symbol for u in uni]
            if args.source == "kite" and args.futures:
                names += [u.future_symbol for u in uni if u.future_symbol]
            rows = await market_repo.instruments(s, names) + await market_repo.index_instruments(s)
        if args.symbols:
            wanted = set(args.symbols.split(","))
            rows = [r for r in rows if r.symbol in wanted]
        log.info(
            "backfill starting",
            extra={
                "source": args.source,
                "instruments": len(rows),
                "from": start_default.date().isoformat(),
                "to": end.date().isoformat(),
            },
        )

        for n, inst in enumerate(rows, 1):
            start = start_default
            if not args.no_resume:
                async with sessions() as s:
                    last = await market_repo.last_candle_ts(s, inst.symbol, "1m")
                if last is not None:
                    start = max(start, last + timedelta(minutes=1))
            if start >= end:
                continue
            try:
                if fy is not None:
                    if not inst.fyers_symbol:
                        log.warning("no Fyers symbol; skipped", extra={"symbol": inst.symbol})
                        continue
                    m1 = await fy.history(inst.symbol, inst.fyers_symbol, "1m", start, end)
                    d1 = await fy.history(inst.symbol, inst.fyers_symbol, "1d", start, end)
                else:
                    oi = inst.instrument_type == "FUT"
                    m1 = await kite.historical(inst.symbol, inst.token, "1m", start, end, oi=oi)
                    d1 = await kite.historical(inst.symbol, inst.token, "1d", start, end, oi=oi)
            except (FyersTokenError, KiteTokenError) as e:
                raise SystemExit(f"Token rejected ({e}); log in again and re-run: progress is kept.") from e
            except (FyersError, KiteError) as e:
                log.warning("history failed; skipped", extra={"symbol": inst.symbol, "error": str(e)})
                continue
            async with sessions.begin() as s:
                added = await market_repo.upsert_candles(s, derive(m1, cfg) + d1, overwrite=False)
            log.info(
                "backfilled",
                extra={
                    "n": f"{n}/{len(rows)}",
                    "symbol": inst.symbol,
                    "bars_1m": len(m1),
                    "daily": len(d1),
                    "rows_added": added,
                },
            )
    finally:
        await kite.aclose()
        if fy:
            await fy.aclose()
        await engine.dispose()


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.ingest.backfill")
    p.add_argument("--source", choices=["fyers", "kite"], default="fyers")
    p.add_argument("--days", type=int, default=1095)
    p.add_argument("--symbols", help="comma-separated subset")
    p.add_argument("--futures", action="store_true", help="with --source kite: also current-month futures")
    p.add_argument("--no-resume", action="store_true", help="ignore stored candles and refetch the range")
    asyncio.run(backfill(p.parse_args()))


if __name__ == "__main__":
    main()
