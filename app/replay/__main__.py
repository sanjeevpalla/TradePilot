"""Replay CLI (Spec v2 §14.1).

python -m app.replay run --start 2026-12-14 [--end 2026-12-18] [--note "..."]   # runs now, in this process
python -m app.replay queue --start 2026-12-14 [--end ...]                       # the worker runs it
python -m app.replay list
python -m app.replay show ID
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import date

from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import metrics as repo
from app.db.repos import reference as ref_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest.calendar import TradingCalendar
from app.replay.engine import run_replay


async def main(args: argparse.Namespace) -> None:
    settings = Settings()
    setup_logging(settings.log_level)
    loaded = load_config(settings.config_path)
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    clock = SystemClock()
    try:
        if args.cmd in ("run", "queue"):
            start = date.fromisoformat(args.start)
            end = date.fromisoformat(args.end) if args.end else start
            cal = TradingCalendar()
            async with sessions.begin() as s:
                await ref_repo.ensure_config_version(s, loaded.version, loaded.text)
                cal.load(await ref_repo.holidays(s, loaded.config.calendar.segment))
                status = "queued" if args.cmd == "queue" else "running"
                rp = await repo.add_replay(
                    s,
                    start_day=start,
                    end_day=end,
                    config_version=loaded.version,
                    note=args.note,
                    status=status,
                )
                rid = rp.id
            if args.cmd == "queue":
                print(f"replay {rid} queued")
                return
            status = await run_replay(sessions, loaded.config, loaded.version, cal, rid, clock.now)
            async with sessions() as s:
                rp = await repo.get_replay(s, rid)
            print(f"replay {rid}: {status}")
            print(json.dumps(rp.summary if rp else None, indent=2, default=str))
        elif args.cmd == "list":
            async with sessions() as s:
                for r in await repo.replays(s):
                    days = f"{r.days_done}/{r.days_total}"
                    print(f"{r.id:>5} {r.status:<9} {r.start_day}..{r.end_day} days {days} runs {r.runs} "
                          f"cards {r.cards} {r.note or ''}")  # fmt: skip
        elif args.cmd == "show":
            async with sessions() as s:
                r = await repo.get_replay(s, args.id)
            out = None if r is None else {"status": r.status, "error": r.error, "summary": r.summary}
            print(json.dumps(out, indent=2, default=str))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(prog="python -m app.replay")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "queue"):
        q = sub.add_parser(name)
        q.add_argument("--start", required=True)
        q.add_argument("--end")
        q.add_argument("--note")
    sub.add_parser("list")
    sh = sub.add_parser("show")
    sh.add_argument("id", type=int)
    asyncio.run(main(p.parse_args()))
