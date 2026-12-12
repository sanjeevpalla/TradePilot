"""Config loading (HLD §3.2 principle 7).

Two layers:
- ``Settings``: process environment (secrets, connection URLs). Never stored in config_version.
- ``AppConfig``: the versioned YAML file. Its content hash is the config version.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Tier = Literal["session", "off_hours", "holiday"]
SourceType = Literal["filing", "news", "policy", "research", "social"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TP_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://tradepilot:tradepilot@localhost:5432/tradepilot"
    redis_url: str = "redis://localhost:6379/0"
    config_path: Path = Path("config/tradepilot.yaml")
    log_level: str = "INFO"

    # Broker credentials (HLD §12). SecretStr keeps them out of reprs and logs.
    kite_api_key: str = ""
    kite_api_secret: SecretStr = SecretStr("")
    kite_redirect_uri: str = "http://127.0.0.1:8080/api/v1/broker/kite/callback"
    fyers_client_id: str = ""
    fyers_secret_key: SecretStr = SecretStr("")
    fyers_redirect_uri: str = "http://127.0.0.1:8080/api/v1/broker/fyers/callback"
    token_key: SecretStr = SecretStr("")  # Fernet key for access tokens at rest

    # Free data API keys (HLD §5.1.2). A dataset or source that needs one stays off until it is set.
    finnhub_api_key: SecretStr = SecretStr("")
    eia_api_key: SecretStr = SecretStr("")

    # Dashboard / API (HLD §9.1, §12): single user, signed session cookie.
    dashboard_password: SecretStr = SecretStr("")
    api_secret: SecretStr = SecretStr("")  # signs the session cookie
    cookie_secure: bool = False  # True behind HTTPS (phase 2); local http on 127.0.0.1 in phase 1
    session_hours: int = 12

    # Written by the backup container (scripts/pg_backup.py); mounted read-only into the api container.
    backup_status_path: Path = Path("/backups/status.json")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _parse_hhmm(v: str | time) -> time:
    if isinstance(v, time):
        return v
    hh, mm = v.split(":")
    return time(int(hh), int(mm))


class SessionConfig(_Strict):
    market_open: time
    market_close: time

    _hhmm = field_validator("market_open", "market_close", mode="before")(_parse_hhmm)


class PollingTiersConfig(_Strict):
    session_window: tuple[time, time]

    @field_validator("session_window", mode="before")
    @classmethod
    def _window(cls, v: list[str]) -> tuple[time, time]:
        start, end = (_parse_hhmm(x) for x in v)
        return start, end


class HttpConfig(_Strict):
    user_agent: str
    timeout_s: float = 20
    backoff_base_s: float = 5
    backoff_max_s: float = 900
    max_concurrent_per_host: int = 1


class HealthConfig(_Strict):
    stale_after_failures: int = 3


class IngestConfig(_Strict):
    stream_maxlen: int = 10_000
    future_tolerance_s: int = 120


class ExchangeJsonConfig(_Strict):
    fail_threshold: int = 3
    cooloff_s: int = 900
    block_statuses: list[int] = Field(default_factory=lambda: [401, 403, 429])


class CatchupConfig(_Strict):
    """How a source recovers items it missed while TradePilot was down (network, power, restart).

    - ``sitemap``: the publisher's Google News sitemaps (``urls``, newest first), filtered to URLs whose
      path starts with one of ``path_prefixes``. They hold about the last 2 days.
    - ``google_news``: Google News search RSS for ``query`` (e.g. ``site:ndtvprofit.com``), day by day.
    - ``nse_deals_history``: NSE's historical bulk / block / short-selling deals API (``urls[0]``).
    """

    kind: Literal["sitemap", "google_news", "nse_deals_history"]
    urls: list[str] = Field(default_factory=list)
    path_prefixes: list[str] = Field(default_factory=list)
    query: str | None = None
    max_days: int = 7  # gaps longer than this are a backfill job


class SourceConfig(_Strict):
    kind: Literal["rss", "nse_announcements", "nse_large_deals", "finnhub_news", "mospi_release_calendar"]
    source_type: SourceType
    url: str
    interval_s: int | dict[Tier, int]
    daily_budget: int
    publisher: str | None = None
    enabled: bool = True
    tz_default: str | None = None
    referer: str | None = None
    fallback: str | None = None
    requires_key: str | None = None  # Settings field that must be set, e.g. finnhub_api_key
    catchup: CatchupConfig | None = None

    def interval_for(self, tier: Tier) -> int:
        if isinstance(self.interval_s, int):
            return self.interval_s
        return self.interval_s[tier]


DatasetKind = Literal[
    "nse_fo_ban",
    "nse_mwpl",
    "nse_surveillance",
    "nse_event_calendar",
    "nse_corp_actions",
    "nse_participant_oi",
    "nse_bhavcopy",
    "nse_fo_bhavcopy",
    "nse_index_constituents",
    "nse_fii_dii",
    "nse_gift_nifty",
    "nse_option_chain",
    "nsdl_fpi",
    "yahoo_quotes",
    "fred",
    "eia",
    "gdelt",
]


class DatasetConfig(_Strict):
    """A non-news collector writing its own table (HLD §5.1: exchange data, derivatives, macro).

    Scheduled either every ``interval_s`` (per tier) or once a day after each time in ``daily_at`` (IST),
    retrying every ``retry_s`` until it succeeds.
    """

    kind: DatasetKind
    group: Literal["exchange", "derivatives", "macro"]
    url: str
    enabled: bool = True
    interval_s: int | dict[Tier, int] | None = None
    daily_at: list[time] = Field(default_factory=list)
    trading_days_only: bool = False
    in_session_only: bool = False  # only between market open and close on trading days
    retry_s: int = 900
    daily_budget: int = 500
    referer: str | None = None
    requires_key: str | None = None  # Settings field that must be set, e.g. eia_api_key
    catchup_days: int = 0  # dated archives: fetch missed days up to this far back
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("daily_at", mode="before")
    @classmethod
    def _times(cls, v: list[str]) -> list[time]:
        return [_parse_hhmm(x) for x in v]

    @model_validator(mode="after")
    def _one_schedule(self) -> DatasetConfig:
        if (self.interval_s is None) == (not self.daily_at):
            raise ValueError("set exactly one of interval_s or daily_at")
        return self

    def interval_for(self, tier: Tier) -> int:
        if self.interval_s is None:
            raise ValueError("daily dataset has no interval")
        if isinstance(self.interval_s, int):
            return self.interval_s
        return self.interval_s[tier]


class CalendarConfig(_Strict):
    url: str
    segment: str = "CM"
    refresh_interval_s: int = 86_400


CandleInterval = Literal["1m", "5m", "15m", "1d"]


class IndexConfig(_Strict):
    symbol: str  # TradePilot's canonical symbol
    kite: str  # Kite tradingsymbol
    fyers: str  # Fyers symbol


class MarketDataConfig(_Strict):
    stream_window: tuple[time, time]
    candle_close_grace_s: float = 2
    candle_available_delay_s: float = 2
    no_tick_alert_s: float = 30
    ltp_flush_ms: int = 500
    eod_reconcile_at: time
    reference_refresh_at: time
    index_underlyings: list[str]
    indices: list[IndexConfig]
    repair_days: int = 10  # missed trading days re-fetched from Kite historical (power / network outage)
    option_repair_at: time | None = None  # after the close: fill option-chain gaps from Kite (None: off)
    option_repair_days: int = 5

    _hhmm = field_validator("eod_reconcile_at", "reference_refresh_at", "option_repair_at", mode="before")(
        _parse_hhmm
    )

    @field_validator("stream_window", mode="before")
    @classmethod
    def _window(cls, v: list[str]) -> tuple[time, time]:
        start, end = (_parse_hhmm(x) for x in v)
        return start, end


class KiteConfig(_Strict):
    api: str
    ws: str
    login_url: str
    historical_rps: float = 3
    historical_chunk_days: dict[CandleInterval, int]


class FyersConfig(_Strict):
    api: str
    data: str
    symbol_master: str
    history_rps: float = 2
    history_chunk_days: dict[CandleInterval, int]


class AppConfig(_Strict):
    timezone: str
    session: SessionConfig
    polling_tiers: PollingTiersConfig
    http: HttpConfig
    health: HealthConfig
    ingest: IngestConfig
    exchange_json: ExchangeJsonConfig
    sources: dict[str, SourceConfig]
    datasets: dict[str, DatasetConfig] = Field(default_factory=dict)
    calendar: CalendarConfig
    market_data: MarketDataConfig
    kite: KiteConfig
    fyers: FyersConfig

    def enabled_sources(self) -> dict[str, SourceConfig]:
        return {k: v for k, v in self.sources.items() if v.enabled}

    def enabled_datasets(self) -> dict[str, DatasetConfig]:
        return {k: v for k, v in self.datasets.items() if v.enabled}


@dataclass(frozen=True)
class LoadedConfig:
    config: AppConfig
    version: str  # short content hash
    text: str


def load_config(path: Path | str) -> LoadedConfig:
    text = Path(path).read_text(encoding="utf-8")
    cfg = AppConfig.model_validate(yaml.safe_load(text))
    version = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return LoadedConfig(config=cfg, version=version, text=text)
