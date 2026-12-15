"""Pipeline-worker process role: ``python -m app.worker`` (HLD §3.3, §4).

Runs the gatekeeper (M4), the Researcher and the Global Analyst (M5), the strategy pipeline (M6), delivery:
card lifecycle, Telegram, journal (M7), and queued replays (M8).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from redis.asyncio import Redis

from app.core.clock import SystemClock
from app.core.config import Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import reference as ref_repo
from app.db.session import make_engine, make_sessionmaker
from app.delivery.deliver import Notifier
from app.delivery.telegram import Telegram
from app.delivery.worker import run_delivery
from app.gatekeeper.setup import build_gatekeeper
from app.gatekeeper.worker import run_gatekeeper
from app.ingest.calendar import TradingCalendar
from app.intel.worker import run_global_analyst
from app.learning.service import run_learning
from app.nlp.client import NlpClient
from app.replay.worker import run_replays
from app.research.setup import build_llm, build_researcher, llm_mode
from app.research.worker import run_researcher
from app.strategy.worker import run_strategy

log = logging.getLogger("app.worker")


async def main() -> None:
    settings = Settings()
    setup_logging(settings.log_level)
    loaded = load_config(settings.config_path)
    cfg = loaded.config
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    # The loops block on XREAD for up to 30 s (global analyst): redis-py's default 5 s socket timeout would
    # cut every quiet read short, and the loop then sleeps through events instead of listening for them.
    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=60)
    nlp = NlpClient(cfg.gatekeeper.nlp_url, cfg.gatekeeper.embed_timeout_s)
    calendar = TradingCalendar()
    async with sessions.begin() as s:
        await ref_repo.ensure_config_version(s, loaded.version, loaded.text)
        await ref_repo.load_calendar(s, calendar, cfg.calendar.segment)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    gk = build_gatekeeper(loaded, sessions, nlp, SystemClock(), redis)
    llm = build_llm(loaded, settings, sessions)
    rs = build_researcher(loaded, sessions, nlp, llm, SystemClock(), redis)
    tg = Telegram(settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id)
    notifier = Notifier(tg, redis, cfg.delivery.telegram)
    log.info("worker starting", extra={"config_version": loaded.version, "llm": llm_mode(llm),
                                       "telegram": notifier.enabled})  # fmt: skip
    tasks = [
        asyncio.create_task(
            run_gatekeeper(gk, redis, cfg.gatekeeper.batch_size, cfg.gatekeeper.poll_s, stop),
            name="gatekeeper",
        ),
        asyncio.create_task(
            run_researcher(rs, redis, lambda: llm_mode(llm), cfg.researcher.poll_s, stop), name="researcher"
        ),  # fmt: skip
        asyncio.create_task(
            run_global_analyst(sessions, cfg, loaded.version, llm, calendar, SystemClock(), redis, stop),
            name="global_analyst",
        ),
        asyncio.create_task(
            run_strategy(sessions, cfg, loaded.version, calendar, SystemClock(), redis, stop), name="strategy"
        ),
        asyncio.create_task(
            run_delivery(sessions, cfg, settings, llm, notifier, calendar, SystemClock(), redis, stop),
            name="delivery",
        ),
        asyncio.create_task(
            run_replays(sessions, cfg, loaded.version, calendar, SystemClock(), stop), name="replays"
        ),
        asyncio.create_task(
            run_learning(sessions, loaded, llm, calendar, SystemClock(), redis, stop), name="learning"
        ),
    ]
    try:
        await stop.wait()
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await llm.aclose()
        await tg.aclose()
        await nlp.aclose()
        await redis.aclose()
        await engine.dispose()
        log.info("worker stopped")


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
