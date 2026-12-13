"""Global Analyst maintenance: ``python -m app.intel <command>``.

bias [--as-of ISO]     compute and store a Daily Market Bias run now (trigger "manual")
show [--day DATE]      the day's bias runs (default today)
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, date, datetime

from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import intel as repo
from app.db.session import make_engine, make_sessionmaker
from app.intel.global_analyst import run_bias
from app.intel.service import day_of
from app.research.setup import build_llm, llm_mode


def _print(r) -> None:
    reasons = f"  risk-off: {', '.join(r.risk_off_reasons)}" if r.risk_off else ""
    print(f"{r.ts:%Y-%m-%d %H:%M}Z  {r.trigger:<16} {r.label:<8} B={r.score:+.2f}{reasons}")
    for name, i in r.inputs.items():
        v = i.get("value")
        val = f"{v:+.3f}" if isinstance(v, int | float) else "-"
        print(f"    {name:<13} {val:>9}  score {i['score']:+d}  w {i['weight']:.2f}  {i.get('missing', '')}")
    geo = r.geo or {}
    print(f"    geo: {geo.get('severity', 'n/a')} {geo.get('event', '')}  (available: {r.geo_available})")


async def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.intel")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bias")
    b.add_argument("--as-of", type=datetime.fromisoformat)
    sh = sub.add_parser("show")
    sh.add_argument("--day", type=date.fromisoformat)
    a = p.parse_args(argv)

    settings = Settings()
    setup_logging(settings.log_level)
    loaded = load_config(settings.config_path)
    cfg = loaded.config
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    try:
        if a.cmd == "bias":
            t = a.as_of or datetime.now(UTC)
            if t.tzinfo is None:
                t = t.replace(tzinfo=UTC)
            llm = build_llm(loaded, settings, sessions)
            print(f"LLM: {llm_mode(llm)}")
            try:
                _print(await run_bias(sessions, cfg, loaded.version, llm, t, "manual"))
            finally:
                await llm.aclose()
        elif a.cmd == "show":
            day = a.day or day_of(cfg, datetime.now(UTC))
            async with sessions() as s:
                runs = await repo.bias_runs(s, day)
            for r in runs:
                _print(r)
            if not runs:
                print(f"no bias runs on {day}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
