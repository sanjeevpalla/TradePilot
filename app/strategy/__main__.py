"""Strategy pipeline by hand: ``python -m app.strategy <command>``.

run [--as-of ISO] [--symbol X ...]   one pipeline run now or at a past time (trigger "manual" / "replay")
show [--day DATE]                    the day's cards and the candidates that stopped, with the reason
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import reference as ref_repo
from app.db.repos import strategy as repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest.calendar import TradingCalendar
from app.strategy.pipeline import run_pipeline


async def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.strategy")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--as-of", type=datetime.fromisoformat)
    r.add_argument("--symbol", nargs="*")
    sh = sub.add_parser("show")
    sh.add_argument("--day", type=date.fromisoformat)
    a = p.parse_args(argv)

    settings = Settings()
    setup_logging(settings.log_level)
    loaded = load_config(settings.config_path)
    cfg = loaded.config
    tz = ZoneInfo(cfg.timezone)
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    try:
        if a.cmd == "run":
            t = a.as_of or datetime.now(UTC)
            if t.tzinfo is None:
                t = t.replace(tzinfo=UTC)
            cal = TradingCalendar()
            async with sessions() as s:
                cal.load(await ref_repo.holidays(s, cfg.calendar.segment))
            scope = {x.upper() for x in a.symbol} if a.symbol else None
            run = await run_pipeline(sessions, cfg, loaded.version, cal, t, "replay" if a.as_of else "manual",
                                     scope=scope)  # fmt: skip
            print(f"run {run.id}: {run.candidates} candidates, {run.cards} cards, bias {run.bias_label}, "
                  f"regime {run.regime}, {run.duration_ms} ms")  # fmt: skip
            day = run.trading_day
        else:
            day = a.day or datetime.now(tz).date()
        async with sessions() as s:
            cards = await repo.cards_as_of(s, day, datetime.now(UTC))
            cands = await repo.candidates(s, day, limit=200)
        for c in cards:
            side = "LONG" if c.direction > 0 else "SHORT"
            print(
                f"CARD {c.id} {c.symbol} {side} {c.setup} {c.conviction}: entry {c.entry_low}-{c.entry_high} "
                f"SL {c.sl} TP1 {c.tp1} TP2 {c.tp2} ({c.tp2_basis}) qty {c.qty} risk Rs {c.risk_amount:,.0f}"
            )
            print(f"    {c.why}")
        seen: set[str] = set()
        for c in cands:
            if c.symbol in seen or c.selected:
                continue
            seen.add(c.symbol)
            sc = f"S {c.s:+.2f} T {c.t:+.2f}" if c.t is not None else f"S {c.s:+.2f}"
            print(f"  {c.symbol:<12} {c.status:<13} {sc:<16} {c.reason}")
        if not cards and not cands:
            print(f"no candidates on {day}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
