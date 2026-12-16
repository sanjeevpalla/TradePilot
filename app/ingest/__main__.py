"""Ingestor process role: ``python -m app.ingest`` (HLD §3.3, §4)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from redis.asyncio import Redis

from app.core.clock import Clock, SystemClock
from app.core.config import AppConfig, Settings, load_config
from app.core.logging import setup_logging
from app.db.repos import reference as ref_repo
from app.db.session import make_engine, make_sessionmaker
from app.ingest import datasets
from app.ingest.calendar import TradingCalendar, fetch_holidays, past_holiday_rows
from app.ingest.catchup import FeedCatchup
from app.ingest.extra_sources import FinnhubNewsCollector, MospiCalendarCollector, NseLargeDealsCollector
from app.ingest.health import HealthTracker
from app.ingest.http_policy import FetchError, PoliteClient
from app.ingest.jobs import DatasetLoop, JobContext
from app.ingest.market_data import run_daily_jobs, run_market_data, run_price_bands
from app.ingest.nse_filings import NseAnnouncementsCollector
from app.ingest.results_xbrl import run_results_xbrl
from app.ingest.rss import RssCollector
from app.ingest.run_log import heartbeat
from app.ingest.runner import SourceLoop
from app.ingest.sessions import SessionStore, TokenCipher
from app.ingest.store import ItemStore

log = logging.getLogger("app.ingest")


async def refresh_calendar_once(
    sessions, http: PoliteClient, cfg: AppConfig, cal: TradingCalendar, clock: Clock
) -> None:
    async with sessions.begin() as s:  # past years first: NSE's list (current year) wins on overlap
        await ref_repo.upsert_calendar(s, past_holiday_rows(cfg.calendar, clock.now()))
    try:
        rows = await fetch_holidays(http, cfg.calendar, clock.now())
        async with sessions.begin() as s:
            await ref_repo.upsert_calendar(s, rows)
        log.info("trading calendar refreshed", extra={"holidays": len(rows)})
    except (FetchError, ValueError) as e:
        log.error("trading calendar refresh failed", extra={"error": str(e), "alert": True})
    async with sessions() as s:  # stored rows are used even when today's fetch failed
        await ref_repo.load_calendar(s, cal, cfg.calendar.segment)


async def refresh_calendar(
    sessions, http: PoliteClient, cfg: AppConfig, cal: TradingCalendar, clock: Clock, stop: asyncio.Event
) -> None:
    """Re-fetch the calendar daily (HLD §5.1: yearly list, re-checked)."""
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=cfg.calendar.refresh_interval_s)
        if not stop.is_set():
            await refresh_calendar_once(sessions, http, cfg, cal, clock)


async def main() -> None:
    settings = Settings()
    setup_logging(settings.log_level, settings.redis_url)
    loaded = load_config(settings.config_path)
    cfg = loaded.config
    clock = SystemClock()

    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    http = PoliteClient(cfg.http, clock)
    async with sessions.begin() as s:
        await ref_repo.ensure_config_version(s, loaded.version, loaded.text)

    store = ItemStore(sessions, redis, cfg.ingest.stream_maxlen)
    health = HealthTracker(redis, cfg.health.stale_after_failures)
    calendar = TradingCalendar()
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # not available on Windows event loops
            loop.add_signal_handler(sig, stop.set)

    collectors = []
    for name, src in cfg.enabled_sources().items():
        if datasets.missing_key(settings, src.requires_key):
            log.warning(f"{name} off: set TP_{src.requires_key.upper()} in .env", extra={"source": name})
            continue
        tol = cfg.ingest.future_tolerance_s
        if src.kind == "rss":
            catchup = None
            if src.catchup is not None:
                catchup = FeedCatchup(name, src, src.catchup, http, tol, store.recent_keys)
            collectors.append(
                RssCollector(
                    name, src, http, tol, catchup=catchup, last_ok_at=await store.last_fetched_at(name)
                )
            )
        elif src.kind == "nse_announcements":
            collectors.append(
                NseAnnouncementsCollector(
                    name,
                    src,
                    http,
                    cfg.exchange_json,
                    cfg.ingest.future_tolerance_s,
                    last_ok_at=await store.last_fetched_at(name),
                )
            )
        elif src.kind == "nse_large_deals":
            collectors.append(NseLargeDealsCollector(name, src, http, await store.last_fetched_at(name)))
        elif src.kind == "finnhub_news":
            key = settings.finnhub_api_key.get_secret_value()
            collectors.append(FinnhubNewsCollector(name, src, http, key, cfg.ingest.future_tolerance_s))
        elif src.kind == "mospi_release_calendar":
            collectors.append(MospiCalendarCollector(name, src, http))

    dataset_loops = []
    for name, ds_cfg in cfg.enabled_datasets().items():
        if datasets.missing_key(settings, ds_cfg.requires_key):
            log.warning(f"{name} off: set TP_{ds_cfg.requires_key.upper()} in .env", extra={"source": name})
            continue
        ctx = JobContext(name, ds_cfg, cfg, settings, http, sessions, redis, calendar)
        dataset_loops.append(DatasetLoop(datasets.build(ctx), ctx, health, clock, stop))
    log.info(
        "ingestor starting",
        extra={
            "config_version": loaded.version,
            "sources": [c.name for c in collectors],
            "datasets": [d.name for d in dataset_loops],
        },
    )

    # Fetch the calendar before the loops start, so the first tier decision is correct.
    await refresh_calendar_once(sessions, http, cfg, calendar, clock)

    tasks = [
        asyncio.create_task(heartbeat(sessions, clock, stop), name="heartbeat"),
        asyncio.create_task(refresh_calendar(sessions, http, cfg, calendar, clock, stop), name="calendar"),
        asyncio.create_task(run_results_xbrl(sessions, http, cfg, clock, stop), name="results_xbrl"),
    ]
    tasks += [
        asyncio.create_task(SourceLoop(c, store, health, calendar, cfg, clock, stop).run(), name=c.name)
        for c in collectors
    ]
    tasks += [asyncio.create_task(d.run(), name=d.name) for d in dataset_loops]

    # Market data (milestone 2): needs the Kite API key and the token encryption key.
    token_key = settings.token_key.get_secret_value()
    if settings.kite_api_key and token_key:
        sessions_store = SessionStore(sessions, TokenCipher(token_key))
        md_args = (sessions, redis, sessions_store, calendar, cfg, clock, settings.kite_api_key, stop)
        tasks.append(
            asyncio.create_task(
                run_market_data(*md_args, fyers_client_id=settings.fyers_client_id), name="market_data"
            )
        )
        tasks.append(asyncio.create_task(run_price_bands(*md_args), name="price_bands"))
        tasks.append(asyncio.create_task(run_daily_jobs(*md_args), name="market_jobs"))
    else:
        log.warning("market data disabled: set TP_KITE_API_KEY and TP_TOKEN_KEY", extra={"alert": True})
    try:
        await stop.wait()
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await http.aclose()
        await redis.aclose()
        await engine.dispose()
        log.info("ingestor stopped")


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
