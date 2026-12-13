"""Researcher maintenance: ``python -m app.research <command>``.

run                      assess every pending cluster now (the worker does this continuously)
reassess --since DATE    mark clusters first seen since DATE for assessment again (LLM answers are
                         reused from llm_call, so only new inputs cost anything)
sentiment [--symbol X] [--as-of ISO]   S per ticker at a time (default now)
stats                    assessments in the last 24 h
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import update

from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.models import EventCluster
from app.db.repos import clusters as repo
from app.db.repos import reference as ref_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest.calendar import TradingCalendar
from app.nlp.client import NlpClient
from app.research import service
from app.research.setup import build_llm, build_researcher, llm_mode


async def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.research")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    r = sub.add_parser("reassess")
    r.add_argument("--since", type=date.fromisoformat, required=True)
    st = sub.add_parser("sentiment")
    st.add_argument("--symbol")
    st.add_argument("--as-of", type=datetime.fromisoformat)
    sub.add_parser("stats")
    a = p.parse_args(argv)

    settings = Settings()
    setup_logging(settings.log_level)
    loaded = load_config(settings.config_path)
    cfg = loaded.config
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    try:
        if a.cmd == "run":
            nlp = NlpClient(cfg.gatekeeper.nlp_url, cfg.researcher.finbert_timeout_s)
            llm = build_llm(loaded, settings, sessions)
            rs = build_researcher(loaded, sessions, nlp, llm, SystemClock(), None)
            print(f"LLM: {llm_mode(llm)}")
            total = 0
            while (n := await rs.run_batch()) > 0:
                total += n
                print(f"  {total} clusters ...", flush=True)
            print(f"done: {dict(rs.stats)}")
            await llm.aclose()
            await nlp.aclose()
        elif a.cmd == "reassess":
            since = datetime.combine(a.since, datetime.min.time(), UTC)
            async with sessions.begin() as s:
                res = await s.execute(
                    update(EventCluster).where(EventCluster.first_seen >= since).values(research_pending=True)
                )
            print(f"{res.rowcount} clusters queued; `python -m app.research run` or the worker takes them")
        elif a.cmd == "sentiment":
            t = a.as_of or datetime.now(UTC)
            if t.tzinfo is None:
                t = t.replace(tzinfo=UTC)
            cal = TradingCalendar()
            async with sessions() as s:
                cal.load(await ref_repo.holidays(s, cfg.calendar.segment))
                out = await service.sentiment_as_of(s, cfg, cal, t, symbol=a.symbol)
            for ts in sorted(out.values(), key=lambda x: -abs(x.s)):
                print(f"{ts.symbol:<14} S={ts.s:+.3f}")
                for c in ts.contributions[:3]:
                    head = c.headline[:90]
                    print(f"    {c.contribution:+.3f}  [{c.evidence_grade}] {c.event_type:<12} {head}")
            if not out:
                print("no ticker has a non-zero S")
        elif a.cmd == "stats":
            async with sessions() as s:
                print(await repo.research_stats(s, datetime.now(UTC) - timedelta(hours=24)))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
