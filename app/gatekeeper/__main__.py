"""Gatekeeper maintenance: ``python -m app.gatekeeper <command>``.

aliases            add alias candidates for today's universe to config/aliases.yaml (keeps hand edits)
rebuild --all      re-cluster every recorded item (after changing aliases or thresholds); the LLM entity
                   fallback answers from its store where it can, and review decisions are kept;
rebuild --since T  ... or only items fetched since T (ISO time). Stop the worker first.
stats              items by dedup kind and link method over the last 24 h, and the queue size
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from app.core.clock import IST, SystemClock
from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import clusters as repo
from app.db.repos import market as market_repo
from app.db.repos import news as news_repo
from app.db.session import make_engine, make_sessionmaker
from app.gatekeeper import aliases as alias_build
from app.gatekeeper.setup import build_gatekeeper
from app.llm.client import LlmClient
from app.nlp.client import NlpClient


async def _aliases(sessions, loaded) -> None:
    path = Path(loaded.directory) / loaded.config.gatekeeper.aliases_file
    existing = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    today = datetime.now(UTC).astimezone(IST).date()
    async with sessions() as s:
        universe = sorted(await market_repo.universe_symbols_nearest(s, today))
        insts = {i.symbol: i for i in await market_repo.instruments(s, universe)}
        legal = await news_repo.filing_legal_names(s, universe)
    generated = {
        sym: alias_build.candidates(sym, legal.get(sym, []), insts[sym].name if sym in insts else None)
        for sym in universe
    }
    merged = alias_build.merge(existing, generated)
    added = sum(len(merged[k]) - len((existing or {}).get(k) or []) for k in merged)
    path.write_text(alias_build.dump(merged), encoding="utf-8", newline="\n")
    missing = [s for s in universe if not merged.get(s)]
    print(
        f"{path}: {len(universe)} universe symbols, {added} aliases added; no alias for: {missing or 'none'}"
    )


async def _rebuild(sessions, loaded, since: datetime, api_key: str) -> None:
    cfg = loaded.config
    async with sessions.begin() as s:
        n = await repo.reset_since(s, since)
    print(f"reset {n} items fetched since {since.isoformat()}")
    url = cfg.gatekeeper.nlp_url
    nlp = NlpClient(url, cfg.gatekeeper.embed_timeout_s)
    llm = LlmClient(cfg.llm, sessions, api_key)
    gk = build_gatekeeper(loaded, sessions, nlp, SystemClock(), None, llm)
    await gk.warm()
    total = 0
    try:
        while (k := await gk.run_batch()) > 0:
            total += k
            print(f"  {total} processed {dict(gk.stats)}")
    finally:
        await nlp.aclose()
        await llm.aclose()
    print(f"done: {total} items, {dict(gk.stats)}")


async def _stats(sessions) -> None:
    async with sessions() as s:
        st = await repo.dedup_stats(s, datetime.now(UTC) - timedelta(hours=24))
    print(json.dumps(st, default=str, indent=2))


async def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.gatekeeper")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("aliases")
    rb = sub.add_parser("rebuild")
    g = rb.add_mutually_exclusive_group(required=True)
    g.add_argument("--all", action="store_true")
    g.add_argument("--since", type=datetime.fromisoformat)
    sub.add_parser("stats")
    args = p.parse_args()

    settings = Settings()
    setup_logging("WARNING")
    loaded = load_config(settings.config_path)
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    try:
        if args.cmd == "aliases":
            await _aliases(sessions, loaded)
        elif args.cmd == "rebuild":
            since = datetime(2000, 1, 1, tzinfo=UTC) if args.all else args.since
            if since.tzinfo is None:
                since = since.replace(tzinfo=IST)
            await _rebuild(sessions, loaded, since, settings.anthropic_api_key.get_secret_value())
        else:
            await _stats(sessions)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
