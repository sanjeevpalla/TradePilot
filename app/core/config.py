"""Config loading (HLD §3.2 principle 7).

Two layers:
- ``Settings``: process environment (secrets, connection URLs). Never stored in config_version.
- ``AppConfig``: the versioned YAML file. Its content hash is the config version.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time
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
    fred_api_key: SecretStr = SecretStr("")

    # LLM provider (HLD §9.2). Empty: the SDK's own ANTHROPIC_API_KEY is used if set, else LLM tasks are
    # off and take their fallbacks.
    anthropic_api_key: SecretStr = SecretStr("")

    # Telegram notifier (HLD §5.6). Empty: no messages; the dashboard still shows everything.
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""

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
    "nse_symbol_change",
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


class SpecialSessionConfig(_Strict):
    """A special session (Muhurat trading, a weekend budget session): NSE announces its times by circular."""

    date: date
    open: time
    close: time
    description: str = "special session"

    _hhmm = field_validator("open", "close", mode="before")(_parse_hhmm)


class PastHoliday(_Strict):
    """A trading holiday of a year NSE's holiday API no longer returns (it serves the current year only)."""

    date: date
    description: str
    muhurat: bool = False  # Diwali: closed, with a short Muhurat session in the evening (NSE's "*")


class CalendarConfig(_Strict):
    url: str
    segment: str = "CM"
    refresh_interval_s: int = 86_400
    special_sessions: list[SpecialSessionConfig] = Field(default_factory=list)
    past_holidays: list[PastHoliday] = Field(default_factory=list)
    special_warn_days: int = 7  # alert when a marked special session this close has no times configured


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
    band_refresh_s: float = 300  # price bands (circuit limits) re-read from Kite quotes in session (veto 7)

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
    # Backup live feed (HLD §11): taken when Kite has had no ticks this long in session, given back once
    # Kite has streamed this long without a gap, at the next boundary of this many minutes.
    ws: str = "wss://socket.fyers.in/hsm/v1-5/prod"
    index_hsm_map: str = "https://public.fyers.in/sym_details/index_hsm_mapping.json"
    backup_feed: bool = True
    failover_after_s: float = 90
    switch_back_after_s: float = 300
    switch_back_boundary_min: int = 15
    backup_symbols: int = 100  # the plan's live-socket limit (Standard 100, Prime 5,000)
    backup_news_hours: float = 3  # stocks with news this recent are streamed by the backup


class GatekeeperConfig(_Strict):
    """Dedup and entity linking (HLD §5.2, §5.1.4; Spec v2 §6). Thresholds are Spec v2 defaults."""

    aliases_file: str = "aliases.yaml"  # next to this file; part of the config version
    categories_file: str = "filing_categories.yaml"
    exact_window_h: float = 24
    near_dup_jaccard: float = 0.80
    near_dup_window_h: float = 24
    shingle_chars: int = 5
    semantic_cosine: float = 0.88
    semantic_window_h: float = 6
    max_symbols_per_item: int = 3  # more tickers in one headline = a market round-up, not a stock event
    # An item processed this long after it was fetched is a backlog item (worker was down, or a rebuild):
    # it counts as available at fetched_at + assumed_processing_s, not at the late processing time (§5.1.6).
    backlog_after_s: float = 120
    assumed_processing_s: float = 10
    batch_size: int = 200
    poll_s: float = 2
    nlp_url: str = "http://nlp:8001"
    embed_timeout_s: float = 10
    macro_source_types: list[SourceType] = Field(default_factory=lambda: ["policy"])
    macro_keywords: list[str] = Field(default_factory=list)
    # LLM fallback (link_entity, HLD §5.1.4, §9.2) for items the alias table misses that name a candidate
    link_entity_source_types: list[SourceType] = Field(default_factory=lambda: ["news"])
    link_entity_candidates: int = 8  # most candidate stocks shown to the LLM for one item
    link_entity_max_per_day: int = 300  # calls per IST day; past it the item is queued for review
    link_entity_concurrency: int = 4
    # suggest_aliases (HLD §9.2): stocks with no alias and stocks with LLM links get alias suggestions
    suggest_aliases_every_h: float = 6
    suggest_aliases_per_round: int = 10
    review_poll_s: float = 30  # how often decisions taken in the review queue are applied


class CredibilityConfig(_Strict):
    """Source credibility weights w and source tiers (Spec v2 §7.3, HLD §5.3.1)."""

    by_source_type: dict[str, float]
    by_publisher: dict[str, float] = Field(default_factory=dict)  # overrides by_source_type
    wire_publishers: list[str] = Field(default_factory=list)  # tier "wire"
    aggregator_publishers: list[str] = Field(default_factory=list)  # weight "aggregator"
    aggregator_weight: float = 0.6


class EventTypeConfig(_Strict):
    materiality: float
    description: str = ""


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LlmTaskConfig(_Strict):
    """One LLM task method (HLD §9.2). The model ID is exact; a change is a challenger (§10.3)."""

    model: str
    effort: Effort = "low"
    timeout_s: float = 8
    max_tokens: int = 2048
    prompt_version: str = "v1"  # file app/llm/prompts/<task>.<prompt_version>.md
    # Server-side refusal fallback ("default" routes by refusal category); Haiku has none
    fallbacks: str | None = None


class LlmConfig(_Strict):
    """LLM interface (HLD §9.2). Off when ``enabled`` is false or no ANTHROPIC_API_KEY is set: every task
    then takes its fallback (extract_event: FinBERT-only direction, conviction capped at Medium)."""

    enabled: bool = True
    replay_only: bool = False  # answer only from the llm_call store, never call the provider (§6.2)
    # Training cutoff per model, for the pre_cutoff flag on backfilled news (HLD §5.1.6)
    training_cutoff: dict[str, date] = Field(default_factory=dict)
    # USD per 1M input / output tokens, for llm_call.cost_usd
    price_per_mtok: dict[str, tuple[float, float]] = Field(default_factory=dict)
    tasks: dict[str, LlmTaskConfig] = Field(default_factory=dict)
    # LLM API down (HLD §11): the latest call in this window failed (error or timeout) -> conviction is
    # capped at Medium until a call succeeds or the window passes without one.
    outage_window_min: float = 30

    @model_validator(mode="after")
    def _cutoff_known(self) -> LlmConfig:
        task = self.tasks.get("extract_event")
        if self.enabled and task is not None and task.model not in self.training_cutoff:
            raise ValueError(
                f"llm.training_cutoff has no date for {task.model} (extract_event): the pre_cutoff flag "
                "needs it (HLD §5.1.6); take the training data cutoff from the model's card"
            )
        return self


class ResearcherConfig(_Strict):
    """Researcher (HLD §5.3; Spec v2 §7): direction, materiality, novelty, facts, evidence grade, S."""

    batch_size: int = 20
    poll_s: float = 2
    concurrency: int = 4  # clusters assessed in parallel (LLM calls are the slow part)
    finbert_timeout_s: float = 10
    # FinBERT direction needs P(positive) - P(negative) at least this far from 0; otherwise neutral
    finbert_min_margin: float = 0.35
    half_life_min: float = 120  # Spec v2 §7.4
    novelty_window_h: float = 72  # an earlier cluster with the same ticker and event type in this window...
    repeat_novelty: float = 0.5  # ...makes this one a repeat: n = this instead of 1
    minor_factor: float = 0.5  # materiality x this when the LLM marks the event minor (Spec v2 §7.2 notes)
    skip_llm_event_types: list[str] = Field(default_factory=lambda: ["routine"])  # direction 0, no LLM call
    max_text_chars: int = 4000  # per item text sent to the LLM
    backlog_after_s: float = 120  # same rule as the gatekeeper (HLD §5.1.6)
    assumed_processing_s: float = 15
    merge_min_sources: int = 2  # merge_facts (HLD §5.2) on clusters with this many independent sources


class ResultsXbrlConfig(_Strict):
    """Quarterly results from NSE's integrated filing XBRL (HLD §5.3.1): revenue, profit and margins are
    parsed, not read by the LLM. A stock is checked while it has results news or a results board meeting."""

    enabled: bool = True
    url: str = "https://www.nseindia.com/api/integrated-filing-results"
    filing_type: str = "Integrated Filing- Financials"
    poll_s: float = 60  # how often the wanted stocks are looked at
    retry_s: float = 300  # one stock's filing list at most this often
    lookback_h: float = 48  # results news this recent makes a stock wanted
    budget: int = 3000  # requests a day (lists and XBRL files)
    max_bytes: int = 30_000_000  # an XBRL file larger than this is refused (integrated filings run ~7 MB)


class EvidenceConfig(_Strict):
    """Evidence grade (HLD §5.3.1). Until evidence_calibration is fitted from the labelled set (§10.2),
    direction accuracy comes from these provisional per-tier values, lowered when FinBERT and the LLM
    disagree or when there is no LLM reading."""

    grade_a_min_accuracy: float = 0.85
    grade_b_min_accuracy: float = 0.70
    provisional_accuracy: dict[str, float] = Field(
        default_factory=lambda: {
            "exchange": 0.85,
            "wire": 0.80,
            "media": 0.75,
            "research": 0.70,
            "social": 0.5,
        }
    )
    finbert_only_penalty: float = 0.05
    disagreement_penalty: float = 0.15


class QuantConfig(_Strict):
    """Quant agent (Spec v2 §8). Weights sum to 1 and are re-fitted only out of sample (Spec v2 §14)."""

    weights: dict[str, float] = Field(
        default_factory=lambda: {"vwap": 0.25, "ema": 0.20, "rsi": 0.15, "rvol": 0.15, "oi": 0.15, "rs": 0.10}
    )
    ema_fast: int = 9
    ema_slow: int = 21
    rsi_period: int = 14
    rsi_overbought: float = 75
    rsi_oversold: float = 25
    atr_period: int = 14
    adx_period: int = 14
    opening_range_bars: int = 3  # 09:15–09:30 on 5-minute candles
    rvol_days: int = 20
    max_bar_age_s: float = 600  # no card when the newest 5-minute candle closed longer ago (feed gap, halt)
    swing_bars: int = 2  # fractal: bars on each side

    @field_validator("weights")
    @classmethod
    def _sum_to_one(cls, w: dict[str, float]) -> dict[str, float]:
        if abs(sum(w.values()) - 1) > 1e-6:
            raise ValueError(f"quant weights must sum to 1, not {sum(w.values())}")
        return w


class BiasInputConfig(_Strict):
    """One market bias input (Spec v2 §7.6): +1 at or beyond ``bullish``, -1 at or beyond ``bearish``."""

    weight: float
    bullish: float
    bearish: float
    max_age_h: float  # older observations count as missing


class GlobalAnalystConfig(_Strict):
    """Daily Market Bias (Spec v2 §7.6; HLD §5.3). Thresholds in % except FII flow in Rs crore."""

    run_at: list[time] = Field(default_factory=lambda: [time(8, 45), time(11, 0), time(13, 0)])
    inputs: dict[str, BiasInputConfig] = Field(default_factory=dict)
    bullish_at: float = 0.3
    bearish_at: float = -0.3
    risk_off_vix_pct: float = 10.0  # India VIX up more than this
    risk_off_spx_pct: float = -1.5  # S&P futures down more than this
    geo_lookback_h: float = 18  # macro clusters read by flag_geo_risk
    # the geo-risk flag turns on (or off) only when this many runs in a row with an LLM answer agree
    geo_confirm_runs: int = Field(2, ge=1, le=5)
    geo_max_clusters: int = 40
    macro_rerun_min_s: float = 600  # a macro cluster re-runs the bias at most this often

    @field_validator("run_at", mode="before")
    @classmethod
    def _times(cls, v: list) -> list[time]:
        return [_parse_hhmm(x) for x in v]


class ReactionConfig(_Strict):
    """Market reaction per (cluster, ticker) (HLD §5.3.2; Spec v2 §7.5). Thresholds are provisional and are
    tuned in paper trading. 5-min ATR units unless the name says daily."""

    active_h: float = 3  # an event is followed on every candle close while younger than this
    drift_days: int = 5  # pre-event drift window in sessions
    rvol_days: int = 20
    priced_in_atr: float = 2.0  # Spec v2 §7.5: moved more than this since the first report = late
    late_s_multiplier: float = 0.5  # S is multiplied by this for a late card (Spec v2 §7.5)
    pre_drift_daily_atr: float = 1.0  # 5-day drift net of Nifty, daily ATR units
    pre_drift_60m_atr: float = 2.0  # last-hour drift net of Nifty
    gap_daily_atr: float = 0.75  # opening gap after an out-of-session event, daily ATR units
    confirm_atr: float = 0.5  # abnormal return with the news
    contradict_atr: float = 0.5  # abnormal return against the news
    rvol_min: float = 1.5


class RegimeConfig(_Strict):
    """Market regime label (HLD §5.3.3): recorded on every pipeline run; it does not change the score."""

    risk_off_vix_pct: float = 15  # India VIX up this much on the day
    high_vol_percentile: float = 80  # India VIX above this percentile of its last year
    vix_lookback_days: int = 250
    vix_min_days: int = 60  # fewer daily closes than this: high_vol is not judged
    adx_trend: float = 25  # Nifty ADX(14) on 15-minute bars
    adx_period: int = 14
    ema_period: int = 20
    bar_minutes: int = 15
    event_day_keywords: list[str] = Field(default_factory=list)  # decision headlines that make an event day
    event_dates: dict[date, str] = Field(default_factory=dict)  # scheduled: RBI policy, Union Budget, ...


CONVICTIONS = ("Low", "Medium", "High")


class PlanConfig(_Strict):
    """Battle plan (Spec v2 §9.3). Long rules; Short is the mirror."""

    sl_atr: float = 1.5  # SL = worst entry - 1.5 ATR, or the swing low - 0.1 ATR if tighter
    swing_buffer_atr: float = 0.1
    max_sl_pct: float = 1.2  # veto 11: SL farther than this % of price
    tp1_r: float = 2.0  # first target, in R from the worst fill
    tp_step_r: float = 0.5  # each next target this much further
    max_targets: int = Field(6, ge=1, le=9)  # the ladder stops at the next chart level, or after this many
    breakout_rvol: float = 1.5
    breakout_zone_atr: float = 0.2  # breakout entry zone: OR high to OR high + this ATR
    # the entry zone is at most this many R deep from the worst fill, so the stop stays below every fill
    # (a pullback zone EMA9-VWAP can be wider than 1.5 ATR); 0: no cap
    max_zone_r: float = Field(0.5, ge=0, le=1)
    valid_min: int = 45
    # the entry opens when the candle of this many minutes in progress at the card closes (0: at once), so
    # a spike in the minutes right after the card can neither fill it nor make it "missed"
    entry_after_candle_min: int = Field(5, ge=0, le=15)
    force_exit: time = time(15, 15)

    _hhmm = field_validator("force_exit", mode="before")(_parse_hhmm)


class DeliveryConfig(_Strict):
    """Card delivery and lifecycle (HLD §5.6, §7.3)."""

    explain_timeout_s: float = 8.0  # LLM "Why" budget; the template stays when it runs out
    journal_sync_s: int = 60  # Kite orders / trades read every this many seconds in session
    match_window_min: int = 90  # a fill matches a card from approval to this many minutes after
    telegram: bool = True  # send to Telegram when the bot token and chat id are set
    no_trade_day_at: time = time(9, 20)  # a risk-off bias at this time sends the No-Trade Day note
    kite_login_check_at: time = time(9, 0)
    watchlist_at: time = time(9, 5)  # pre-market watchlist (HLD §7.1): top stocks by |S| at this time
    watchlist_size: int = Field(10, ge=1, le=50)
    watchlist_min_s: float = Field(0.05, ge=0, le=1)  # leave out stocks with |S| below this (noise)
    # paper trading: the tracker's fills go into the journal as Taken, no human needed (source "paper");
    # a row the trader wrote or a Kite fill is never overwritten. Turn off before trading real money.
    paper_auto_take: bool = False

    _hhmm = field_validator("no_trade_day_at", "kite_login_check_at", "watchlist_at", mode="before")(
        _parse_hhmm
    )


class CostsConfig(_Strict):
    """Per-trade costs for intraday NSE equity (Spec v2 §14.1). Zerodha MIS rates; check them against your
    broker's current charge sheet. Percentages are of the order value."""

    brokerage_pct: float = 0.03  # per executed order ...
    brokerage_max: float = 20.0  # ... capped at Rs 20
    stt_sell_pct: float = 0.025  # sell side only
    exchange_pct: float = 0.00297  # NSE transaction charge, both sides
    sebi_per_crore: float = 10.0  # both sides
    stamp_buy_pct: float = 0.003  # buy side only
    gst_pct: float = 18.0  # on brokerage + exchange + SEBI
    slippage_pct: float = 0.05  # each side, on top of the worst fill in the entry zone


class GatesConfig(_Strict):
    """Go-live gates (Spec v2 §14.3, HLD §10.2), on paper results after costs."""

    min_trades: int = 100
    min_expectancy_r: float = 0.15
    min_profit_factor: float = 1.3
    max_drawdown_r: float = 8.0
    positive_months: int = 2  # of the last 3 months
    beat_technical_r: float = 0.05  # full system minus technical-only expectancy


class KillSwitchConfig(_Strict):
    """Pause new cards (HLD §10.2); resumed only by the trader with a review note."""

    enabled: bool = True
    window: int = 20  # rolling expectancy over the last N closed cards (needs N of them)
    max_drawdown_r: float = 8.0  # from the equity peak
    consecutive_sl: int = 5  # across days


class MetricsConfig(_Strict):
    costs: CostsConfig = Field(default_factory=CostsConfig)
    gates: GatesConfig = Field(default_factory=GatesConfig)
    kill_switch: KillSwitchConfig = Field(default_factory=KillSwitchConfig)
    min_cell_trades: int = 30  # breakdown cells with fewer trades are shown, not used for decisions
    veto_review_min: int = 50  # a veto is reviewed when its rejections (>= this many) ...
    veto_review_avg_r: float = 0.1  # ... average above this theoretical R
    random_seed: int = 7  # random baseline, reproducible


class ReplayConfig(_Strict):
    run_in_session: bool = False  # queued replays wait for the market to close (CPU stays with live)
    poll_s: float = 10.0


ENTRY_MODES = ("fixed", "tolerance", "follow", "market")  # market: shadow only, not a live mode


class EntryConfig(_Strict):
    """How a card's entry fills (Long rules; Short is the mirror). ``mode``:
    fixed: the zone set when the card is made; tolerance: its top raised by ``tolerance_atr`` ATR (R from
    the higher worst fill); follow: a pullback zone moves with EMA9 / VWAP at each 5-minute close until it
    fills, the stop and targets with it (R unchanged); market (shadow only): filled at the first tradable
    candle's open, stop and targets moved with it. ``trend_guard``: a 5-minute close below VWAP or EMA21
    cancels a waiting card. ``confirm_fill``: the 1-minute candle touching the zone must close at or above its
    top. ``shadow``: variants priced for every candidate (Metrics, entry modes): mode[+guard][+confirm]."""

    mode: Literal["fixed", "tolerance", "follow"] = "fixed"
    tolerance_atr: float = Field(0.1, ge=0, le=1)
    trend_guard: bool = False
    confirm_fill: bool = False
    guard_buffer_atr: float = Field(0.15, ge=0, le=2)  # +guardb: the close must be this many ATR beyond
    shadow: list[str] = Field(
        default_factory=lambda: [
            "fixed", "fixed+guard", "fixed+confirm", "tolerance", "tolerance+guard", "follow", "follow+guard",
            "follow+guard+confirm", "follow+confirm", "follow+guardb+confirm", "follow+guard2+confirm",
            "market",
        ]
    )  # fmt: skip

    @field_validator("shadow")
    @classmethod
    def _variants(cls, v: list[str]) -> list[str]:
        for name in v:
            mode, *flags = name.split("+")
            guards = [f for f in flags if f in ("guard", "guardb", "guard2")]
            if (
                mode not in ENTRY_MODES
                or len(guards) > 1
                or any(f not in (*guards, "confirm") for f in flags)
            ):
                raise ValueError(f"unknown entry variant {name!r}: mode[+guard|+guardb|+guard2][+confirm]")
        return v

    @property
    def live_variant(self) -> str:
        return self.mode + ("+guard" if self.trend_guard else "") + ("+confirm" if self.confirm_fill else "")


class StrategyConfig(_Strict):
    """Ranking, selection, conviction and sizing (Spec v2 §9; HLD §5.4)."""

    s_weight: float = 0.6
    t_weight: float = 0.4
    s_min: float = 0.30
    t_min: float = 0.20
    cards_per_side: int = 1  # per day, with card_limit per_side
    # per_side: at most cards_per_side Long and Short cards a day. taken: cards keep coming, any direction,
    # until max_taken trades are taken today (a Kite fill in the journal; in replays, the entry triggering)
    card_limit: Literal["per_side", "taken"] = "per_side"
    max_taken: int = 2
    # a card that expired or was missed with no entry does not block a new card on the stock, up to
    # max_cards_per_stock cards a day (a cancelled, live or traded card still blocks)
    recard_after_no_entry: bool = True
    max_cards_per_stock: int = Field(2, ge=1, le=5)
    capital: float = 500_000  # Rs, for sizing
    risk_pct: dict[str, float] = Field(default_factory=lambda: {"High": 1.0, "Medium": 0.75, "Low": 0.5})
    mis_leverage: float = 5  # position value <= capital x this (broker MIS margin)
    # One pool for the day: a card's position value <= capital x pool_leverage less what open trades hold
    # (filled in the journal, not yet exited; replays: triggered, not closed). Off: each card on its own.
    capital_pool: bool = False
    pool_leverage: float = Field(1.0, gt=0)
    # Pool split: each card's position value <= the pool / the day's trade slots (max_taken with card_limit
    # taken, else 2 x cards_per_side), so one card cannot take the room the next trade needs
    pool_split: bool = False
    liquidity_cap_pct: float = 1.0  # position value <= this % of the average 5-minute traded value
    high_at: float = 0.65  # |Score| for High conviction
    medium_at: float = 0.45
    max_stops: int = 2  # veto 2: stop-losses in a day
    max_loss_r: float = 2.0  # veto 2: loss in R in a day
    # Event types that move too fast for a manual entry (alpha-decay study, HLD §10.0): never carded
    excluded_event_types: list[str] = Field(default_factory=list)
    plan: PlanConfig = Field(default_factory=PlanConfig)
    entry: EntryConfig = Field(default_factory=EntryConfig)


class EventWindow(_Strict):
    """A scheduled macro event (veto 5): no cards from `at` - window to (`until` or `at`) + window."""

    at: datetime
    label: str
    until: datetime | None = None  # end of a long event, e.g. the Budget speech

    @field_validator("at", "until")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("give the time zone, e.g. 2027-02-05T10:00:00+05:30")
        return v

    @property
    def end(self) -> datetime:
        return self.until or self.at


class VetoConfig(_Strict):
    """Veto chain (Spec v2 §10). Only vetoes 4, 9 and 10 may be switched off."""

    disabled: list[int] = Field(default_factory=list)
    start: time = time(9, 30)  # veto 1: no new cards before / after
    end: time = time(13, 30)
    directionless_adx: float = 18  # veto 4: Nifty ADX(14, 5-min) below this ...
    directionless_range_pct: float = 0.35  # ... and first-hour range below this %
    event_windows: list[EventWindow] = Field(default_factory=list)  # veto 5: RBI, Budget, US CPI, FOMC
    event_window_min: float = 30
    event_warn_days: int = 75  # alert when no event is configured this far ahead (RBI meets every ~2 months)
    min_adv_cr: float = 100  # veto 6: average daily traded value, Rs crore
    max_spread_pct: float = 0.05
    circuit_pct: float = 1.0  # veto 7: within this % of the price band
    rsi_long_max: float = 75  # veto 8
    rsi_short_min: float = 25
    # veto 9: futures OI (Kite), then the stock's option chain (NSE), then FII index futures positioning
    oc_max_age_min: float = 45  # option chain older than this: futures OI only (HLD §11)
    oc_strikes: int = 10  # strikes nearest the price, nearest expiry
    oc_tilt: float = 0.8  # writing this one-sided against the trade ((put - call OI change) / both)
    oc_min_activity: float = 0.05  # ... with today's OI change at least this share of the strikes' OI
    fii_lookback_days: int = 60  # FII long share of index futures ranked against these trading days
    fii_extreme_pct: float = 10  # bottom (top) this % against a Long (Short): conviction one step lower

    _hhmm = field_validator("start", "end", mode="before")(_parse_hhmm)

    @field_validator("disabled")
    @classmethod
    def _overridable(cls, v: list[int]) -> list[int]:
        bad = sorted(set(v) - {4, 9, 10})
        if bad:
            raise ValueError(f"vetoes {bad} cannot be switched off (only 4, 9 and 10)")
        return v


class ReviewConfig(_Strict):
    """Card reviews (HLD §10.3): thresholds of the rule-based first guess, and the LLM draft budget."""

    enabled: bool = True
    poll_s: int = 60
    timeout_s: float = (
        60.0  # draft_card_review budget; the trader classifies without a draft when it runs out
    )
    batch: int = 5  # reviews drafted per pass
    macro_move_pct: float = 0.5  # Nifty against the trade by this much during it: macro shock
    execution_gap_r: float = 0.5  # entry slippage, or trader R below the plan's R, by this much: execution
    too_slow_min: float = 30.0  # news to entry slower than this ...
    too_slow_move_atr: float = 1.0  # ... with the stock already this far along: too slow
    never_worked_r: float = 0.25  # best move under this: the news was read wrong
    worked_then_failed_r: float = 1.0  # best move at least this, then the stop: technical failure


class ChallengerConfig(_Strict):
    """Champion and challenger (HLD §10.3): both replayed on the same recorded days, compared after costs."""

    default_days: int = 20  # trading days replayed when a proposal names no period
    min_delta_r: float = 0.05  # challenger expectancy must beat the champion's by this much
    min_trades: int = 30  # entered cards the challenger needs in the period to be judged


class RefitConfig(_Strict):
    """Walk-forward re-fit of weights and thresholds on all priced candidates (HLD §10.3), quarterly."""

    enabled: bool = True
    min_cards: int = 100  # live paper cards closed before the first re-fit
    fit_months: int = 4  # fit on this many months, test on the next one
    min_fit_trades: int = 20  # picks a parameter set needs in a fit window
    min_test_trades: int = 30  # out-of-sample picks over all test months
    s_weight: list[float] = Field(default_factory=lambda: [0.4, 0.5, 0.6, 0.7, 0.8])
    s_min: list[float] = Field(default_factory=lambda: [0.2, 0.25, 0.3, 0.35, 0.4])
    t_min: list[float] = Field(default_factory=lambda: [0.1, 0.15, 0.2, 0.25, 0.3])


class LearningConfig(_Strict):
    """Learning loop (HLD §10.3): scheduled, out-of-sample, approved by the trader."""

    reviews: ReviewConfig = Field(default_factory=ReviewConfig)
    challenger: ChallengerConfig = Field(default_factory=ChallengerConfig)
    refit: RefitConfig = Field(default_factory=RefitConfig)


class AlphaDecayConfig(_Strict):
    """Monthly alpha-decay study (HLD §10.0): the move left for a trade entered after each delay."""

    enabled: bool = True
    delays_s: list[int] = Field(default_factory=lambda: [30, 60, 120, 300, 900])
    horizon_min: int = 60  # the move is measured to this many minutes after publication (15:15 at most)
    min_events: int = 30  # cells with fewer events are shown, not used to exclude an event type
    too_fast_share: float = 0.5  # less than this share of the move left at the p75 delay: too fast
    assumed_total_delay_s: int = 300  # publication to entry fill until enough journal fills exist
    min_fills: int = 20  # journal fills before the measured p75 replaces the assumed delay


class LatencyConfig(_Strict):
    """Latency budget (HLD §10.0): p95 targets per stage, and the trader delay used for realistic fills."""

    # p95 budget in seconds per processing stage, from fetched_at to the card sent
    budgets_s: dict[str, float] = Field(
        default_factory=lambda: {"gatekeeper": 2, "research": 10, "pipeline": 2, "delivery": 10, "total": 60}
    )
    assumed_trader_delay_s: float = 120  # sent -> entry fill, until enough journal fills exist
    min_fills: int = 20  # journal fills before the measured p75 replaces the assumed delay
    report_days: int = 30


class GuardConfig(_Strict):
    """Failure handling (HLD §11): when cards pause, what is excluded, and the system alerts."""

    feed_stale_s: float = 180  # in session: no candle closed for this long -> feed treated as down
    feed_grace_s: float = 180  # ... counted from the open, so the first minute bar has time to close
    news_silent_min: float = 10  # no news source polled successfully for this long -> cards pause
    require_bias: bool = True  # no market bias today -> no cards (fail safe)
    unexplained_gap_pct: float = 15  # open this far from the previous close, no corporate action today
    kite_reminder_at: time = time(8, 30)  # Telegram reminder when Kite is not logged in
    dashboard_url: str = "http://localhost:8080"  # in the reminder
    pipeline_fail_alert: int = 2  # consecutive failed live runs before an alert
    clock_drift_s: float = 1.0
    ntp_server: str = "pool.ntp.org"
    ntp_every_min: float = 15
    inferred_ts_pct: float = 5  # items of a source today with an inferred timestamp ...
    inferred_ts_base_days: int = 14  # ... unless the source was already above it over these days (by design)
    inferred_ts_min_items: int = 20
    llm_window: int = 100  # last N researched cluster versions ...
    llm_baseline_days: int = 30  # ... against the average over this many days
    llm_ratio: float = 2.0  # alert when a failure rate reaches this multiple of its average
    llm_recover_ratio: float = 1.5  # ... and end the alert only below this multiple (no flapping)
    llm_min_rate: float = 0.05  # and is at least this (a 0% average would alert on one failure)
    broker_check_every_min: float = 10  # token check (profile call) on trading days from 06:00 to the close
    kite_safe_login_after: time = time(7, 30)  # a Kite login from 06:00 to this may be cancelled by Zerodha
    ingestor_stale_s: float = 180  # no ingestor heartbeat (every 30 s) for this long -> alert
    api_health_url: str = "http://api:8000/healthz"  # checked by the delivery worker
    delivery_stale_s: float = 180  # checked by the API: the delivery worker sends every other alert
    log_alert_repeat_min: float = 60  # the same alert-flagged log message at most this often on Telegram

    _hhmm = field_validator("kite_reminder_at", "kite_safe_login_after", mode="before")(_parse_hhmm)


class EvaluationConfig(_Strict):
    """Labelled evaluation set and evidence calibration (HLD §10.2, §5.3.1)."""

    direction_target: float = 0.75  # positive vs negative, neutral labels excluded
    event_type_target: float = 0.80
    entity_target: float = 0.95
    min_cell_items: int = 30  # calibration cells smaller than this fall back to a coarser cell
    queue_days: int = 30  # the labelling queue samples clusters from the last N days
    monthly_goal: int = 50  # labels a month (the set grows from live clusters)
    refresh_s: int = 600  # the Researcher reloads the calibration table this often
    alpha_decay: AlphaDecayConfig = Field(default_factory=AlphaDecayConfig)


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
    gatekeeper: GatekeeperConfig = Field(default_factory=GatekeeperConfig)
    credibility: CredibilityConfig | None = None
    event_types: dict[str, EventTypeConfig] = Field(default_factory=dict)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    researcher: ResearcherConfig = Field(default_factory=ResearcherConfig)
    results_xbrl: ResultsXbrlConfig = Field(default_factory=ResultsXbrlConfig)
    evidence: EvidenceConfig = Field(default_factory=EvidenceConfig)
    quant: QuantConfig = Field(default_factory=QuantConfig)
    global_analyst: GlobalAnalystConfig = Field(default_factory=GlobalAnalystConfig)
    reaction: ReactionConfig = Field(default_factory=ReactionConfig)
    regime: RegimeConfig = Field(default_factory=RegimeConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    vetoes: VetoConfig = Field(default_factory=VetoConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    metrics: MetricsConfig = Field(default_factory=MetricsConfig)
    replay: ReplayConfig = Field(default_factory=ReplayConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    evaluation: EvaluationConfig = Field(default_factory=EvaluationConfig)
    latency: LatencyConfig = Field(default_factory=LatencyConfig)
    guard: GuardConfig = Field(default_factory=GuardConfig)

    def enabled_sources(self) -> dict[str, SourceConfig]:
        return {k: v for k, v in self.sources.items() if v.enabled}

    def enabled_datasets(self) -> dict[str, DatasetConfig]:
        return {k: v for k, v in self.datasets.items() if v.enabled}


@dataclass(frozen=True)
class LoadedConfig:
    config: AppConfig
    version: str  # short content hash of the main file and its side files
    text: str  # main file, then each side file after a "# --- file: <name>" line
    directory: Path
    side_files: dict[str, str]  # file name -> text (aliases, filing categories)

    def side_yaml(self, name: str) -> Any:
        text = self.side_files.get(name)
        return yaml.safe_load(text) if text else None


def load_config(path: Path | str) -> LoadedConfig:
    """Load the master YAML and its versioned side files (aliases, filing categories: HLD §5.1.6
    "aliases are versioned"). The config version hashes all of them, so a changed alias is a new version."""
    path = Path(path)
    main = path.read_text(encoding="utf-8")
    cfg = AppConfig.model_validate(yaml.safe_load(main))
    side: dict[str, str] = {}
    for name in (cfg.gatekeeper.aliases_file, cfg.gatekeeper.categories_file):
        f = path.parent / name
        if f.is_file():
            side[name] = f.read_text(encoding="utf-8")
    text = main + "".join(f"\n# --- file: {n}\n{t}" for n, t in sorted(side.items()))
    version = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]  # unchanged when there are no side files
    return LoadedConfig(config=cfg, version=version, text=text, directory=path.parent, side_files=side)
