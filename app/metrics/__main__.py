"""Metrics by hand: ``python -m app.metrics <command>``.

entry-modes --start DATE [--end DATE] [--replay ID] [--force]
    price the entry variants (strategy.entry.shadow) for the days' priced candidates that lack them
    (all of them with --force), then print the comparison: cards, and every distinct setup
entry-study --start DATE --end DATE [--symbol X ...] [--workers N] [--out FILE]
    the entry variants over history on technical setups only (app.metrics.entry_study): every stock's
    first setup a day per direction, priced on 1-minute candles; tables overall, by setup, side, half
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, date, datetime, timedelta

from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.session import make_engine, make_sessionmaker
from app.delivery.tracking import price_entry_modes
from app.metrics import entry_study, service


def _table(title: str, rows: list[dict]) -> None:
    print(f"\n{title}")
    head = f"{'variant':24} {'plans':>5} {'fills':>5} {'fill%':>6} {'runs':>4} {'caught':>6} {'false%':>6} "
    print(head + f"{'win%':>5} {'R/fill':>7} {'R/plan':>7} {'total R':>8}")

    def pc(x: float | None) -> str:
        return "-" if x is None else f"{x * 100:.0f}"

    def r(x: float | None) -> str:
        return "-" if x is None else f"{x:+.2f}"

    for v in rows:
        name = v["name"] + (" *" if v["live"] else "")
        counts = f"{v['plans']:>5} {v['fills']:>5} {pc(v['fill_rate']):>6} {v['runs']:>4} {v['caught']:>6}"
        rates = f"{pc(v['false_rate']):>6} {pc(v['win_rate']):>5} {r(v['avg_r']):>7} {r(v['r_per_plan']):>7}"
        print(f"{name:24} {counts} {rates} {v['total_r']:>+8.2f}")


async def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.metrics")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("entry-modes")
    e.add_argument("--start", type=date.fromisoformat, required=True)
    e.add_argument("--end", type=date.fromisoformat)
    e.add_argument("--replay", type=int)
    e.add_argument("--force", action="store_true")
    st = sub.add_parser("entry-study")
    st.add_argument("--start", type=date.fromisoformat, required=True)
    st.add_argument("--end", type=date.fromisoformat, required=True)
    st.add_argument("--symbol", nargs="*")
    st.add_argument("--workers", type=int, default=8)
    st.add_argument("--out", help="write every setup as JSON lines")
    a = p.parse_args(argv)

    settings = Settings()
    setup_logging(settings.log_level)
    cfg = load_config(settings.config_path).config
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    try:
        if a.cmd == "entry-study":
            setups = await entry_study.run_study(sessions, cfg, a.start, a.end, symbols=a.symbol,
                                                 workers=a.workers)  # fmt: skip
            if a.out:
                entry_study.dump(setups, a.out)
            rep = entry_study.report(setups, cfg)
            print(f"\n{rep['setups']} setups, {a.start} to {a.end}; * = the live variant")
            for k, rows in rep.items():
                if k != "setups":
                    _table(k, rows)
            return
        end = a.end or a.start
        now = datetime.now(UTC)
        d, priced = a.start, 0
        while d <= end:
            priced += await price_entry_modes(sessions, cfg, d, now, a.replay, force=a.force)
            d += timedelta(days=1)
        print(f"priced {priced} candidates; * = the live variant (strategy.entry)")
        async with sessions() as s:
            rep = await service.entry_modes(s, cfg, a.start, end, a.replay)
        _table("Cards issued", rep["cards"])
        _table("Every distinct setup (day, stock, side), as if issued", rep["setups"])
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
