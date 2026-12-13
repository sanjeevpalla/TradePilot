"""Market reaction to an event: ``python -m app.reaction <cluster_id> [--symbol X] [--as-of ISO]``."""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime

from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import reference as ref_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest.calendar import TradingCalendar
from app.reaction.service import reaction_as_of

FIELDS = ("move_atr", "pre_drift_5d_atr", "pre_drift_60m_atr", "abnormal_nifty_atr", "abnormal_sector_atr",
          "rvol", "gap_pct", "rs_sector_pct", "vwap_atr")  # fmt: skip


async def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.reaction")
    p.add_argument("cluster_id", type=int)
    p.add_argument("--symbol")
    p.add_argument("--as-of", type=datetime.fromisoformat)
    a = p.parse_args(argv)
    settings = Settings()
    setup_logging(settings.log_level)
    cfg = load_config(settings.config_path).config
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    t = a.as_of or datetime.now(UTC)
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    try:
        cal = TradingCalendar()
        async with sessions() as s:
            cal.load(await ref_repo.holidays(s, cfg.calendar.segment))
            found = await reaction_as_of(s, cfg, cal, a.cluster_id, t, symbol=a.symbol)
        if found is None:
            print(f"event {a.cluster_id} not found or not available at {t.isoformat()}")
            return
        for r in found[1]:
            print(f"{r.symbol:<12} news {r.direction:+d}  {r.state}{'  LATE' if r.late else ''}")
            print("    " + "  ".join(f"{f}={getattr(r, f)}" for f in FIELDS))
            for line in r.reasons + [f"note: {n}" for n in r.notes]:
                print(f"    {line}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
