"""Run datasets by hand: ``uv run python -m app.ingest.datasets_cli run|backfill ...`` (HLD §5.1.5).

- ``run NAME [NAME ...]`` (or ``run all``): one run now, ignoring the schedule; prints rows stored.
- ``backfill NAME --days N``: dated NSE archives (bhavcopy, F&O bhavcopy, participant OI, MWPL) for
  the last N days, skipping days already stored, one request a second. Past days are stamped as
  available at their scheduled publication time, so replays see them only from then (§5.1.6).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib

from redis.asyncio import Redis

from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import reference as ref_repo
from app.db.repos import symbols as symbols_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest import datasets
from app.ingest.calendar import TradingCalendar
from app.ingest.http_policy import PoliteClient
from app.ingest.jobs import JobContext

DATED = {"nse_mwpl", "nse_bhavcopy", "nse_fo_bhavcopy", "nse_participant_oi"}


async def main(args: argparse.Namespace) -> None:
    settings = Settings()
    setup_logging(settings.log_level)
    cfg = load_config(settings.config_path).config
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    clock = SystemClock()
    http = PoliteClient(cfg.http, clock)
    calendar = TradingCalendar()
    async with sessions() as s:
        calendar.load(await ref_repo.holidays(s, cfg.calendar.segment))
    names = list(cfg.datasets) if args.names == ["all"] else args.names
    try:
        for name in names:
            ds_cfg = cfg.datasets.get(name)
            if ds_cfg is None:
                print(f"{name}: unknown dataset (see datasets: in config/tradepilot.yaml)")
                continue
            if datasets.missing_key(settings, ds_cfg.requires_key):
                print(f"{name}: skipped, set TP_{(ds_cfg.requires_key or '').upper()} in .env")
                continue
            backfill = args.cmd == "backfill"
            if backfill:
                if name not in DATED:
                    print(f"{name}: backfill works for {', '.join(sorted(DATED))}")
                    continue
                ds_cfg = ds_cfg.model_copy(update={"catchup_days": args.days, "daily_budget": args.days + 50})
            ctx = JobContext(name, ds_cfg, cfg, settings, http, sessions, redis, calendar, backfill=backfill)
            try:
                n = await datasets.build(ctx).run(clock.now())
                print(f"{name}: {n} rows")
            except Exception as e:
                print(f"{name}: FAILED {type(e).__name__}: {e}")
        if args.cmd == "backfill":  # archive days fetched under a stock's old symbol join its new one
            async with sessions.begin() as s:
                renamed = await symbols_repo.apply_symbol_changes(s)
            print(f"symbol changes applied: {renamed or 'none needed'}")
    finally:
        await http.aclose()
        await redis.aclose()
        await engine.dispose()


def cli() -> None:
    p = argparse.ArgumentParser(prog="python -m app.ingest.datasets_cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run datasets once now")
    r.add_argument("names", nargs="+", help="dataset names, or 'all'")
    b = sub.add_parser("backfill", help="fetch dated NSE archives for the last N days")
    b.add_argument("names", nargs="+")
    b.add_argument("--days", type=int, default=365)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main(p.parse_args()))


if __name__ == "__main__":
    cli()
