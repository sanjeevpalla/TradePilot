"""Response models. They define the OpenAPI schema that the React client's types are generated from."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel


class LoginRequest(BaseModel):
    password: str


class Me(BaseModel):
    authenticated: bool


class SourceHealth(BaseModel):
    name: str
    kind: str
    source_type: str  # news sources: filing / news / policy; datasets: exchange / derivatives / macro
    publisher: str | None
    enabled: bool
    status: str  # ok / failing / stale / unknown / disabled / needs key
    failures: int
    last_ok: datetime | None
    last_error: str | None
    last_new: int | None
    total_items: int
    items_today: int
    last_fetched_at: datetime | None


class FeedStatus(BaseModel):
    status: str  # up / down / unknown
    detail: str | None
    at: datetime | None


class BrokerSessionStatus(BaseModel):
    broker: str
    configured: bool  # API keys and TP_TOKEN_KEY are set, so the dashboard can start a login
    valid: bool
    user_id: str | None
    obtained_at: datetime | None
    expires_at: datetime | None


class BrokerLoginStart(BaseModel):
    url: str  # the broker's own login page; the browser goes there and comes back to the callback


class BackupStatus(BaseModel):
    status: Literal["ok", "stale", "failed", "unknown"]  # unknown: no backup container / no status yet
    last_ok_at: datetime | None
    file: str | None
    size_bytes: int | None
    error: str | None


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    now: datetime
    config_version: str
    trading_day: bool
    tier: str
    feed: FeedStatus
    brokers: list[BrokerSessionStatus]
    sources: list[SourceHealth]
    backup: BackupStatus


class NewsOut(BaseModel):
    id: int
    source: str
    source_type: str
    publisher: str | None
    source_category: str | None
    headline: str
    body: str | None
    url: str | None
    symbol: str | None
    published_at: datetime
    fetched_at: datetime
    available_at: datetime | None
    ts_quality: str
    source_lag_s: float


class NewsPage(BaseModel):
    items: list[NewsOut]
    next_before_id: int | None


class InstrumentOut(BaseModel):
    symbol: str
    name: str | None
    kind: str  # EQ / INDEX
    future_symbol: str | None
    lot_size: int | None
    fyers_symbol: str | None
    ltp: float | None
    prev_close: float | None
    change_pct: float | None


class CandleOut(BaseModel):
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: int
    oi: int | None
    source: str


class CoverageRow(BaseModel):
    symbol: str
    bars_1m: int
    first_1m: datetime | None
    last_1m: datetime | None
    bars_1d: int
    first_1d: datetime | None
    last_1d: datetime | None


class Coverage(BaseModel):
    computed_at: datetime
    symbols: list[CoverageRow]


class DatasetTable(BaseModel):
    table: str
    rows: int
    latest: date | datetime | None  # latest date described, or latest fetch time


class DowntimeGap(BaseModel):
    start: datetime  # last heartbeat before the gap
    end: datetime  # ingestor back
    seconds: int
    clean_stop: bool  # stopped on purpose (restart / shutdown), not a power cut or crash


class Downtime(BaseModel):
    running_since: datetime | None
    last_seen_at: datetime | None  # last heartbeat (every 30 s)
    downtimes: list[DowntimeGap]


class Datasets(BaseModel):
    computed_at: datetime
    tables: list[DatasetTable]
