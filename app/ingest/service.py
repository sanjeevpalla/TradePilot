"""Public read interface of the ingest module (HLD §3.3 rule 3).

The API and, later, other modules read recorded news, market data and source health only through these
functions. Pipeline reads that feed decisions must use the point-in-time functions (``as_of``); the
dashboard views here show everything stored.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST, polling_tier
from app.core.config import AppConfig, Settings
from app.db.models import Candle, NewsItem
from app.db.repos import datasets as datasets_repo
from app.db.repos import market as market_repo
from app.db.repos import news as news_repo
from app.db.repos import ops as ops_repo
from app.ingest import broker_check, broker_login
from app.ingest.broker_check import CheckResult
from app.ingest.broker_login import BrokerLoginError, LoginResult
from app.ingest.candles import Bar, ist_midnight, with_forming
from app.ingest.sessions import SessionStore, TokenCipher

__all__ = ["BrokerLoginError", "CheckResult", "LoginResult"]


@dataclass(frozen=True)
class BrokerStatus:
    broker: str
    valid: bool
    user_id: str | None
    obtained_at: datetime | None
    expires_at: datetime | None
    checked_at: datetime | None = None  # last token check that got an answer
    rejected_at: datetime | None = None  # the broker refused the token (valid is then False)
    check_detail: str | None = None
    early: bool = False  # Kite login during the morning reset window: Zerodha may cancel it


def _needs_key(settings: Settings | None, field: str | None) -> bool:
    if not field or settings is None:
        return False
    value = getattr(settings, field, "")
    return not (value.get_secret_value() if hasattr(value, "get_secret_value") else value)


async def source_health(
    redis: Redis, cfg: AppConfig, settings: Settings | None = None
) -> list[dict[str, Any]]:
    """Health of news sources and datasets. Datasets report ``source_type`` = their group
    (exchange / derivatives / macro); ``last_new`` is the rows stored by their last run."""
    entries: list[tuple[str, Any, str, str | None]] = [
        (name, src, src.source_type, src.publisher) for name, src in cfg.sources.items()
    ]
    entries += [(name, ds, ds.group, None) for name, ds in cfg.datasets.items()]
    out = []
    for name, c, source_type, publisher in entries:
        h = await redis.hgetall(f"health:{name}")
        needs_key = _needs_key(settings, c.requires_key)
        status = "disabled" if not c.enabled else "needs key" if needs_key else h.get("status", "unknown")
        out.append(
            {
                "name": name,
                "kind": c.kind,
                "source_type": source_type,
                "publisher": publisher,
                "enabled": c.enabled and not needs_key,
                "status": status,
                "failures": int(h.get("failures") or 0),
                "last_ok": h.get("last_ok") or None,
                "last_error": (f"set TP_{(c.requires_key or '').upper()} in .env" if needs_key else None)
                or h.get("last_error")
                or None,
                "last_new": int(h["last_new"]) if h.get("last_new") else None,
            }
        )
    return out


async def feed_status(redis: Redis) -> dict[str, str | None]:
    h = await redis.hgetall("feed:kite")
    return {
        "status": h.get("status", "unknown"),
        "detail": h.get("detail") or None,
        "source": h.get("source") or "kite",  # fyers while the backup feed is live
        "at": h.get("at") or None,
    }


async def broker_status(
    session: AsyncSession, broker: str, now: datetime, cfg: AppConfig | None = None
) -> BrokerStatus:
    row = await market_repo.broker_session_status(session, broker)
    if row is None:
        return BrokerStatus(broker, False, None, None, None)
    live = row.expires_at > now
    early = (
        broker == "kite" and live and cfg is not None
        and broker_check.early_risk(
            row.obtained_at, cfg.guard.kite_safe_login_after, row.checked_at, row.rejected_at
        )
    )  # fmt: skip
    return BrokerStatus(
        broker, live and row.rejected_at is None, row.user_id, row.obtained_at, row.expires_at,
        row.checked_at, row.rejected_at if live else None, row.check_detail, bool(early),
    )  # fmt: skip


async def check_broker_token(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, cfg: AppConfig, broker: str, now: datetime
) -> CheckResult:
    """Ask the broker whether the stored token still works, and record the answer."""
    if not broker_configured(settings, broker):
        return CheckResult(broker, "none")
    store = SessionStore(sessions, TokenCipher(settings.token_key.get_secret_value()))
    return await broker_check.check_token(store, settings, cfg, broker, now)


def early_login(at: datetime, cfg: AppConfig) -> bool:
    return broker_check.early_login(at, cfg.guard.kite_safe_login_after)


def broker_configured(settings: Settings, broker: str) -> bool:
    return not broker_login.missing_settings(settings, broker)


async def start_broker_login(redis: Redis, settings: Settings, cfg: AppConfig, broker: str) -> str:
    """Login URL on the broker's own page, carrying a one-time state (raises BrokerLoginError)."""
    return await broker_login.start(redis, settings, cfg, broker)


async def finish_broker_login(
    redis: Redis,
    settings: Settings,
    cfg: AppConfig,
    sessions: async_sessionmaker[AsyncSession],
    broker: str,
    params: dict[str, str],
    now: datetime,
) -> LoginResult:
    """Handle the broker's redirect: check the state, exchange the code, store the token encrypted."""
    return await broker_login.finish(redis, settings, cfg, sessions, broker, params, now)


async def recording_stats(session: AsyncSession, now: datetime) -> list[tuple[str, str, int, int, datetime]]:
    since = ist_midnight(now.astimezone(IST).date())
    return await news_repo.source_stats(session, since)


def session_tier(now: datetime, is_trading_day: bool, cfg: AppConfig) -> str:
    return polling_tier(now, is_trading_day, cfg.polling_tiers.session_window)


async def list_news(session: AsyncSession, **filters: Any) -> list[NewsItem]:
    return await news_repo.list_news(session, **filters)


async def universe(session: AsyncSession, redis: Redis, day: date) -> list[dict[str, Any]]:
    rows = await market_repo.universe_rows(session, day)
    indices = await market_repo.index_instruments(session)
    symbols = [i.symbol for _, i in rows] + [i.symbol for i in indices]
    prev = await market_repo.prev_daily_close(session, symbols, ist_midnight(day))
    missing = [s for s in symbols if s not in prev]
    if missing:  # no daily candle yet (stocks before their first backfill): NSE's bhavcopy close
        prev |= await market_repo.prev_bhavcopy_close(session, missing, day)
    for sym, f in (await market_repo.ex_today_factors(session, list(prev), day)).items():
        prev[sym] /= f  # a split or bonus goes ex today: yesterday's close on today's share count
    ltps = await redis.mget([f"ltp:{s}" for s in symbols]) if symbols else []
    ltp = {s: float(v) for s, v in zip(symbols, ltps, strict=True) if v is not None}

    def row(inst, future_symbol: str | None) -> dict[str, Any]:
        last, pc = ltp.get(inst.symbol), prev.get(inst.symbol)
        return {
            "symbol": inst.symbol,
            "name": inst.name,
            "kind": inst.instrument_type,
            "future_symbol": future_symbol,
            "lot_size": inst.lot_size,
            "fyers_symbol": inst.fyers_symbol,
            "ltp": last,
            "prev_close": pc,
            "change_pct": (last / pc - 1) * 100 if last is not None and pc else None,
        }

    return [row(i, None) for i in indices] + [row(i, u.future_symbol) for u, i in rows]


async def candles(
    session: AsyncSession,
    symbol: str,
    interval: str,
    days: int,
    now: datetime,
    limit: int,
    redis: Redis | None = None,
    cfg: AppConfig | None = None,
) -> list[Bar]:
    """Stored bars, brought up to now with the forming bar and the live price when ``redis`` is given."""
    start = now - timedelta(days=days)
    rows = [_bar(r) for r in await market_repo.candles_range(session, symbol, interval, start, None, limit)]
    if redis is None or cfg is None:
        return rows
    today = ist_midnight(now.astimezone(IST).date())
    since = max(today, rows[-1].ts) if rows and interval not in ("1m", "1d") else today
    today_1m = (
        [_bar(r) for r in await market_repo.candles_range(session, symbol, "1m", since, None, 400)]
        if interval != "1m"
        else []
    )
    try:
        v = await redis.get(f"ltp:{symbol}")
    except Exception:
        v = None
    ltp = float(v) if v is not None else None
    return with_forming(rows, today_1m, interval, ltp, now, cfg.session.market_close)[-limit:]


def _bar(r: Candle) -> Bar:
    return Bar(r.symbol, r.interval, r.ts, r.o, r.h, r.l, r.c, r.volume, r.oi, r.source)


async def dataset_tables(session: AsyncSession) -> list[dict[str, Any]]:
    """Rows and latest date per milestone-3 table, for the dashboard."""
    counts = await datasets_repo.dataset_counts(session)
    return [{"table": t, "rows": n, "latest": latest} for t, (n, latest) in counts.items()]


BACKUP_STALE_AFTER = timedelta(hours=26)  # nightly backup plus slack
OFFSITE_STALE_AFTER = timedelta(hours=28)  # the nightly dump's age once copied: the upload follows it


def _offsite_status(o: dict | None, now: datetime) -> dict[str, Any]:
    """The off-site copy: ok, stale, failed, off (not set up) or unknown (older backup container)."""
    if not o:
        return {
            "status": "unknown",
            "last_ok_at": None,
            "file": None,
            "error": None,
            "kept": None,
            "failures": 0,
        }
    last_ok = datetime.fromisoformat(o["last_ok_at"]) if o.get("last_ok_at") else None
    status = o.get("status", "unknown")
    if status == "ok" and (last_ok is None or now - last_ok > OFFSITE_STALE_AFTER):
        status = "stale"
    return {
        "status": status,
        "last_ok_at": last_ok,
        "file": o.get("file"),
        "error": o.get("error"),
        "kept": o.get("kept"),
        "failures": int(o.get("failures") or 0),
    }


def backup_status(settings: Settings, now: datetime) -> dict[str, Any]:
    """The backup container's last result (status.json). ``stale``: no good backup for over 26 h."""
    try:
        data = json.loads(settings.backup_status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "status": "unknown",
            "last_ok_at": None,
            "file": None,
            "size_bytes": None,
            "error": None,
            "offsite": _offsite_status(None, now),
        }
    last_ok = datetime.fromisoformat(data["last_ok_at"]) if data.get("last_ok_at") else None
    status = data.get("status", "unknown")
    if status == "ok" and (last_ok is None or now - last_ok > BACKUP_STALE_AFTER):
        status = "stale"
    return {
        "status": status,
        "last_ok_at": last_ok,
        "file": data.get("file"),
        "size_bytes": data.get("size_bytes"),
        "error": data.get("error"),
        "offsite": _offsite_status(data.get("offsite"), now),
    }


async def downtime(session: AsyncSession) -> dict[str, Any]:
    """The ingestor's current run and the gaps between runs (PC off, power cut, crash, restart)."""
    run = await ops_repo.current_run(session)
    gaps = await ops_repo.downtimes(session)
    return {
        "running_since": run.started_at if run else None,
        "last_seen_at": run.last_seen_at if run else None,
        "downtimes": [
            {"start": g.start, "end": g.end, "seconds": round(g.seconds), "clean_stop": g.clean_stop}
            for g in gaps
        ],
    }


async def coverage(session: AsyncSession) -> dict[str, Any]:
    m1 = await market_repo.candle_counts(session, "1m")
    d1 = await market_repo.candle_counts(session, "1d")
    symbols = sorted(set(m1) | set(d1))
    return {
        "symbols": [
            {
                "symbol": s,
                "bars_1m": m1.get(s, (0, None, None))[0],
                "first_1m": m1.get(s, (0, None, None))[1],
                "last_1m": m1.get(s, (0, None, None))[2],
                "bars_1d": d1.get(s, (0, None, None))[0],
                "first_1d": d1.get(s, (0, None, None))[1],
                "last_1d": d1.get(s, (0, None, None))[2],
            }
            for s in symbols
        ]
    }
