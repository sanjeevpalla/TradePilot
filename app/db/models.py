"""ORM models for milestone 1: recording (HLD §5.1.5, §5.1.6, §8.2).

Only repositories (app/db/repos) issue queries against these tables.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TS_QUALITIES = ("exchange_exact", "feed", "inferred", "backfill_assumed")
EMBEDDING_DIM = 384  # bge-small / e5-small (HLD §14)
# new: started a cluster; semantic: joined one as a new source; near: joined as a duplicate (syndicated)
# source; exact: same URL or headline as an item already clustered; dropped: no universe ticker, no macro tag
DEDUP_KINDS = ("new", "semantic", "near", "exact", "dropped")


class Base(DeclarativeBase):
    pass


class ConfigVersion(Base):
    __tablename__ = "config_version"

    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    yaml: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Instrument(Base):
    __tablename__ = "instrument"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    token: Mapped[int | None] = mapped_column(BigInteger)
    fyers_symbol: Mapped[str | None] = mapped_column(String(64))
    isin: Mapped[str | None] = mapped_column(String(12), index=True)
    name: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list | None] = mapped_column(JSONB)
    sector: Mapped[str | None] = mapped_column(String(64))
    sector_index: Mapped[str | None] = mapped_column(String(64))
    lot_size: Mapped[int | None] = mapped_column(Integer)
    fo_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    instrument_type: Mapped[str] = mapped_column(String(8), default="EQ")  # EQ / FUT / INDEX
    exchange: Mapped[str] = mapped_column(String(8), default="NSE")
    underlying: Mapped[str | None] = mapped_column(String(32))  # FUT: the stock symbol
    expiry: Mapped[date | None] = mapped_column(Date)
    tick_size: Mapped[float | None] = mapped_column(Float)
    exchange_token: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Universe(Base):
    """Daily F&O universe, read as of the decision date (HLD §5.1.6 "Other point-in-time inputs")."""

    __tablename__ = "universe"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    future_symbol: Mapped[str | None] = mapped_column(String(32))  # current-month future
    adv_cr: Mapped[float | None] = mapped_column(Float)
    in_ban: Mapped[bool | None] = mapped_column(Boolean)
    mwpl_pct: Mapped[float | None] = mapped_column(Float)
    asm_stage: Mapped[str | None] = mapped_column(String(16))
    gsm_stage: Mapped[str | None] = mapped_column(String(16))


class BrokerSession(Base):
    """Daily broker access tokens, encrypted at rest (HLD §12). Login stays manual."""

    __tablename__ = "broker_session"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)  # kite / fyers
    user_id: Mapped[str | None] = mapped_column(String(64))
    access_token_enc: Mapped[str] = mapped_column(Text)
    obtained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # token check (HLD §11): a profile call during the day; a broker can cancel a token before it expires
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    check_detail: Mapped[str | None] = mapped_column(Text)


class TradingCalendar(Base):
    """One row per non-normal day. A weekday with no row is a normal trading day."""

    __tablename__ = "trading_calendar"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    segment: Mapped[str] = mapped_column(String(8), primary_key=True)
    is_holiday: Mapped[bool] = mapped_column(Boolean)
    session_type: Mapped[str] = mapped_column(String(16), default="normal")  # normal / special
    open_time: Mapped[time | None] = mapped_column(Time)
    close_time: Mapped[time | None] = mapped_column(Time)
    description: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NewsItem(Base):
    """Every raw item the collectors see, with the four point-in-time timestamps (HLD §5.1.6).

    Recording stores everything; entity linking, dedup and FinBERT run later and set
    processed_at / available_at. A NULL available_at means "not usable by any decision yet".
    """

    __tablename__ = "news_item"
    __table_args__ = (
        UniqueConstraint("source", "source_uid", name="uq_news_item_source_uid"),
        CheckConstraint(f"ts_quality IN {TS_QUALITIES}", name="ck_news_item_ts_quality"),
        Index("ix_news_item_fetched_at", "fetched_at"),
        Index("ix_news_item_available_at", "available_at"),
        Index("ix_news_item_symbol_published", "symbol", "published_at"),
        Index("ix_news_item_content_hash", "content_hash"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64))  # config key, e.g. nse_filings_json
    source_type: Mapped[str] = mapped_column(
        String(16)
    )  # filing / news / policy / research / social / backfill
    publisher: Mapped[str | None] = mapped_column(String(64))
    source_uid: Mapped[str] = mapped_column(Text)  # stable id within the source (seq_id, guid, url)
    source_category: Mapped[str | None] = mapped_column(Text)  # exchange filing category (HLD §5.1.4)
    url: Mapped[str | None] = mapped_column(Text)
    headline: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    symbol: Mapped[str | None] = mapped_column(String(32))  # set at ingest only when the source states it
    isin: Mapped[str | None] = mapped_column(String(12))
    content_hash: Mapped[str] = mapped_column(String(64))  # normalized headline hash, for exact dedup later

    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ts_quality: Mapped[str] = mapped_column(String(20))

    cluster_id: Mapped[int | None] = mapped_column(BigInteger)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    raw: Mapped[dict] = mapped_column(JSONB)  # original payload, kept for audit and re-parsing

    # Set by the gatekeeper (milestone 4, HLD §5.2)
    url_hash: Mapped[str | None] = mapped_column(String(64))  # SHA-256 of the canonical URL
    dedup_kind: Mapped[str | None] = mapped_column(String(12))  # DEDUP_KINDS
    link: Mapped[dict | None] = mapped_column(JSONB)  # {symbols, method, macro, matched}


class Candle(Base):
    """TimescaleDB hypertable (HLD §8.2). Filled from milestone 2 (Kite / Fyers)."""

    __tablename__ = "candle"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    interval: Mapped[str] = mapped_column(String(8), primary_key=True)  # 1m / 5m / 15m / 1d
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)  # candle open time
    o: Mapped[float] = mapped_column(Float)
    h: Mapped[float] = mapped_column(Float)
    l: Mapped[float] = mapped_column(Float)  # noqa: E741
    c: Mapped[float] = mapped_column(Float)
    volume: Mapped[int] = mapped_column(BigInteger)
    oi: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(16))  # kite / fyers / nse_bhavcopy


# -- Milestone 3: exchange data, derivatives and macro (HLD §5.1, §5.1.2, §8.2) -------------------------
# Every row carries fetched_at: daily data is usable from when TradePilot saw it, not from the date it
# describes (HLD §5.1.6).


class PriceBand(Base):
    """A stock's price band (lower / upper circuit limit) from ``ts`` on, recorded when it changes (veto 7).
    F&O stocks have NSE's dynamic bands, which can widen during the session."""

    __tablename__ = "price_band"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    lower: Mapped[float] = mapped_column(Float)
    upper: Mapped[float] = mapped_column(Float)


class FinancialResult(Base):
    """One quarterly results filing from NSE's integrated filing XBRL (HLD §5.3.1), append-only: a revision
    is a new row. Values are in rupees (EPS per share), keyed as in ``app.ingest.results_xbrl.CONCEPTS``."""

    __tablename__ = "financial_result"
    __table_args__ = (Index("ix_financial_result_symbol_end", "symbol", "period_end"),)

    xbrl_url: Mapped[str] = mapped_column(Text, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    basis: Mapped[str] = mapped_column(String(12))  # consolidated / standalone
    format: Mapped[str] = mapped_column(String(8))  # ind-as / bank
    audited: Mapped[bool] = mapped_column(Boolean)
    revision: Mapped[bool] = mapped_column(Boolean)
    values: Mapped[dict] = mapped_column(JSONB)
    seq_id: Mapped[str | None] = mapped_column(String(24))
    filed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # NSE broadcast (or revision) time
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # usable by decisions from
    ts_assumed: Mapped[bool] = mapped_column(Boolean)  # fetched long after filing: available_at = filed_at


class EntityReview(Base):
    """Review queue for entity linking (HLD §5.1.4). ``link``: an item the LLM linked (method llm, grade C
    until approved) or could not link (llm_failed: waits for a symbol from the candidates). ``alias``: an
    alias suggested by suggest_aliases. Decisions are taken in the dashboard and applied by the gatekeeper
    (``applied_at``); an approved alias (``add_alias``) links items seen from ``decided_at`` on."""

    __tablename__ = "entity_review"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(8))  # link / alias
    method: Mapped[str] = mapped_column(String(16))  # llm / llm_failed / suggest
    item_id: Mapped[int | None] = mapped_column(BigInteger)
    symbol: Mapped[str | None] = mapped_column(String(32))
    candidates: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default="{}")
    alias: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), server_default="pending")  # pending / approved / rejected
    add_alias: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Watchlist(Base):
    """The pre-market watchlist (HLD §7.1): top stocks by |S| as of ``as_of`` (09:05), informational only."""

    __tablename__ = "watchlist"
    trading_day: Mapped[date] = mapped_column(Date, primary_key=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bias_label: Mapped[str | None] = mapped_column(String(16))
    no_trade: Mapped[bool] = mapped_column(Boolean)
    items: Mapped[list] = mapped_column(JSONB)


class SymbolChange(Base):
    """NSE symbol changes (symbolchange.csv): rows of the old symbol dated before ``effective`` are renamed
    in the market-history tables (``repos.symbols.apply_symbol_changes``)."""

    __tablename__ = "symbol_change"

    old_symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    effective: Mapped[date] = mapped_column(Date, primary_key=True)
    new_symbol: Mapped[str] = mapped_column(String(32))
    company: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FoBan(Base):
    """Stocks in the F&O ban period for a trade date (veto V7)."""

    __tablename__ = "fo_ban"

    date: Mapped[date] = mapped_column(Date, primary_key=True)  # trade date the ban applies to
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Mwpl(Base):
    """Market-wide position limit usage per stock at the close of ``date`` (veto V7)."""

    __tablename__ = "mwpl"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    mwpl: Mapped[int] = mapped_column(BigInteger)
    open_interest: Mapped[int] = mapped_column(BigInteger)
    fut_eq_oi: Mapped[float] = mapped_column(Float)
    mwpl_pct: Mapped[float] = mapped_column(Float)  # future-equivalent OI as % of MWPL
    limit_next_day: Mapped[str | None] = mapped_column(Text)  # e.g. "No Fresh Positions"
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Surveillance(Base):
    """ASM / GSM surveillance lists as published on ``date`` (veto V7)."""

    __tablename__ = "surveillance"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    list: Mapped[str] = mapped_column(String(16), primary_key=True)  # ASM-LT / ASM-ST / GSM ...
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    stage: Mapped[str | None] = mapped_column(String(32))
    description: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CorporateEvent(Base):
    """Upcoming results dates and board meetings (veto V5)."""

    __tablename__ = "corporate_event"
    __table_args__ = (UniqueConstraint("symbol", "event_date", "purpose", name="uq_corporate_event"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    event_type: Mapped[str] = mapped_column(String(32))  # results / board_meeting / dividend / fund_raising
    event_date: Mapped[date] = mapped_column(Date, index=True)
    purpose: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # point-in-time availability


class CorporateAction(Base):
    """Splits, bonuses, dividends, rights (HLD §5.1.4 corporate action adjustment)."""

    __tablename__ = "corporate_action"
    __table_args__ = (UniqueConstraint("symbol", "ex_date", "subject", name="uq_corporate_action"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    ex_date: Mapped[date | None] = mapped_column(Date, index=True)
    record_date: Mapped[date | None] = mapped_column(Date)
    action_type: Mapped[str] = mapped_column(
        String(16)
    )  # split / bonus / dividend / rights / buyback / other
    subject: Mapped[str] = mapped_column(Text)
    ratio: Mapped[str | None] = mapped_column(String(32))  # as stated, e.g. "1:1" or "10:2"
    amount: Mapped[float | None] = mapped_column(Float)  # dividend per share, rupees
    adjustment_factor: Mapped[float | None] = mapped_column(Float)  # prices before ex-date ÷ this
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    raw: Mapped[dict] = mapped_column(JSONB)


class IndexConstituent(Base):
    """NSE index membership by date; sets each stock's sector and sector index (HLD §5.1 Reference)."""

    __tablename__ = "index_constituent"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    index_symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    industry: Mapped[str | None] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EqBhavcopy(Base):
    """NSE daily prices with delivery (sec_bhavdata_full)."""

    __tablename__ = "eq_bhavcopy"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    series: Mapped[str] = mapped_column(String(4), primary_key=True)
    prev_close: Mapped[float | None] = mapped_column(Float)
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    last: Mapped[float | None] = mapped_column(Float)
    close: Mapped[float | None] = mapped_column(Float)
    avg_price: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    turnover_lacs: Mapped[float | None] = mapped_column(Float)
    trades: Mapped[int | None] = mapped_column(BigInteger)
    deliv_qty: Mapped[int | None] = mapped_column(BigInteger)
    deliv_pct: Mapped[float | None] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FoBhavcopy(Base):
    """NSE F&O daily: futures rows, and options summed per underlying and expiry (instrument OPT)."""

    __tablename__ = "fo_bhavcopy"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)  # underlying
    instrument: Mapped[str] = mapped_column(String(8), primary_key=True)  # FUTSTK / FUTIDX / OPTSTK / OPTIDX
    expiry: Mapped[date] = mapped_column(Date, primary_key=True)
    close: Mapped[float | None] = mapped_column(Float)
    settle: Mapped[float | None] = mapped_column(Float)
    underlying_close: Mapped[float | None] = mapped_column(Float)
    oi: Mapped[int | None] = mapped_column(BigInteger)
    chg_oi: Mapped[int | None] = mapped_column(BigInteger)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    ce_oi: Mapped[int | None] = mapped_column(BigInteger)
    pe_oi: Mapped[int | None] = mapped_column(BigInteger)
    ce_chg_oi: Mapped[int | None] = mapped_column(BigInteger)
    pe_chg_oi: Mapped[int | None] = mapped_column(BigInteger)
    ce_volume: Mapped[int | None] = mapped_column(BigInteger)
    pe_volume: Mapped[int | None] = mapped_column(BigInteger)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ParticipantOi(Base):
    """Participant-wise OI (FII, DII, Pro, Client) at the close (veto V9; free Sensibull replacement)."""

    __tablename__ = "participant_oi"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    participant: Mapped[str] = mapped_column(String(16), primary_key=True)
    segment: Mapped[str] = mapped_column(String(32), primary_key=True)  # future_index, option_index_call ...
    long_contracts: Mapped[int] = mapped_column(BigInteger)
    short_contracts: Mapped[int] = mapped_column(BigInteger)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OiSnapshot(Base):
    """Intraday option chain per strike (TimescaleDB hypertable). NSE keeps no history of it."""

    __tablename__ = "oi_snapshot"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    expiry: Mapped[date] = mapped_column(Date, primary_key=True)
    strike: Mapped[float] = mapped_column(Float, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)  # NSE snapshot time
    underlying_value: Mapped[float | None] = mapped_column(Float)
    ce_oi: Mapped[int | None] = mapped_column(BigInteger)
    ce_chg_oi: Mapped[int | None] = mapped_column(BigInteger)
    ce_volume: Mapped[int | None] = mapped_column(BigInteger)
    ce_iv: Mapped[float | None] = mapped_column(Float)
    ce_ltp: Mapped[float | None] = mapped_column(Float)
    pe_oi: Mapped[int | None] = mapped_column(BigInteger)
    pe_chg_oi: Mapped[int | None] = mapped_column(BigInteger)
    pe_volume: Mapped[int | None] = mapped_column(BigInteger)
    pe_iv: Mapped[float | None] = mapped_column(Float)
    pe_ltp: Mapped[float | None] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # nse: recorded live; kite: rebuilt after a gap from Kite 1-minute candles (no IV)
    source: Mapped[str] = mapped_column(String(8), server_default="nse")


class IngestRun(Base):
    """One run of the ingestor process: the time between a run's last heartbeat and the next run's
    start is downtime (power cut, crash, PC off), shown on the dashboard with what was recovered."""

    __tablename__ = "ingest_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stopped_cleanly: Mapped[bool] = mapped_column(Boolean, server_default="false")


class MacroSnapshot(Base):
    """Macro and flow values (TimescaleDB hypertable): global futures, FX, yields, flows, GDELT tone."""

    __tablename__ = "macro_snapshot"

    instrument: Mapped[str] = mapped_column(String(32), primary_key=True)  # e.g. SP500_FUT, FII_NET_CR
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)  # observation time
    value: Mapped[float] = mapped_column(Float)
    change_pct: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    meta: Mapped[dict | None] = mapped_column(JSONB)


# -- Milestone 4: gatekeeper (HLD §5.2, §5.1.6 append-only cluster versions, §8.2) ------------------------


class EventCluster(Base):
    """Identity of one real-world event. Everything that changes lives in event_cluster_version."""

    __tablename__ = "event_cluster"
    __table_args__ = (Index("ix_event_cluster_symbols", "symbols", postgresql_using="gin"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(8))  # stock / macro
    symbols: Mapped[list[str]] = mapped_column(ARRAY(String(32)))  # empty for macro
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # earliest published_at
    first_available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_item_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # latest fetched_at
    latest_version: Mapped[int] = mapped_column(Integer)
    has_primary: Mapped[bool] = mapped_column(Boolean)  # holds a filing or regulator release (never merged)
    held: Mapped[bool] = mapped_column(Boolean, server_default="false")  # social-only, waiting confirmation
    research_pending: Mapped[bool] = mapped_column(Boolean, server_default="false")  # Researcher queue


class EventClusterVersion(Base):
    """Append-only: a replay at time t reads the latest version with available_at <= t (HLD §5.1.6)."""

    __tablename__ = "event_cluster_version"
    __table_args__ = (Index("ix_event_cluster_version_available_at", "available_at"),)

    cluster_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    headline: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(String(24))
    event_type_origin: Mapped[str] = mapped_column(String(8))  # rule / llm / none
    direction: Mapped[int | None] = mapped_column(Integer)  # -1 / 0 / +1, Researcher (milestone 5)
    materiality: Mapped[float] = mapped_column(Float)
    novelty: Mapped[float | None] = mapped_column(Float)
    credibility_max: Mapped[float] = mapped_column(Float)  # w_max (Spec v2 §7.3)
    source_tier: Mapped[str] = mapped_column(String(12))  # exchange / wire / media / research / social
    source_count: Mapped[int] = mapped_column(Integer)  # independent sources k (syndicated copies once)
    item_count: Mapped[int] = mapped_column(Integer)
    item_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    facts: Mapped[list | None] = mapped_column(JSONB)
    facts_dropped: Mapped[int] = mapped_column(Integer, server_default="0")
    model_agreement: Mapped[bool | None] = mapped_column(Boolean)
    evidence: Mapped[dict] = mapped_column(JSONB)
    evidence_grade: Mapped[str | None] = mapped_column(String(1))
    pre_cutoff: Mapped[bool] = mapped_column(Boolean, server_default="false")
    trigger_item_id: Mapped[int] = mapped_column(BigInteger)  # the item that caused this version
    stage: Mapped[str] = mapped_column(String(10), server_default="gatekeeper")  # gatekeeper / research
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


LLM_STATUSES = ("ok", "error", "timeout", "refusal", "invalid")


class LlmCall(Base):
    """Every LLM call, for replay and cost (HLD §9.2). An ``ok`` row is reused for the same task, model,
    prompt version and input hash, so a replay never calls the provider again."""

    __tablename__ = "llm_call"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(16))
    input_hash: Mapped[str] = mapped_column(String(64))
    input: Mapped[dict] = mapped_column(JSONB)
    output: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12))
    error: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MarketBias(Base):
    """Daily Market Bias runs (Spec v2 §7.6), append-only; a run is usable from its ``ts``."""

    __tablename__ = "market_bias"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trading_day: Mapped[date] = mapped_column(Date)
    trigger: Mapped[str] = mapped_column(String(16))
    score: Mapped[float] = mapped_column(Float)
    label: Mapped[str] = mapped_column(String(10))
    risk_off: Mapped[bool] = mapped_column(Boolean)
    risk_off_reasons: Mapped[list[str]] = mapped_column(ARRAY(Text))
    inputs: Mapped[dict] = mapped_column(JSONB)
    missing: Mapped[list[str]] = mapped_column(ARRAY(Text))
    geo: Mapped[dict | None] = mapped_column(JSONB)
    geo_available: Mapped[bool] = mapped_column(Boolean)
    config_version: Mapped[str] = mapped_column(String(32))


# -- Milestone 6: strategy layer (HLD §5.4-5.5, §8.2) ------------------------------------------------------

CARD_STATUSES = ("new", "triggered", *(f"tp{i}" for i in range(1, 10)),
                 "target", "sl", "break_even", "trail_stop", "expired", "missed", "cancelled",
                 "force_exit")  # fmt: skip


class PipelineRun(Base):
    """One pipeline run; ``ts`` is its point-in-time cut-off (as_of)."""

    __tablename__ = "pipeline_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trading_day: Mapped[date] = mapped_column(Date)
    trigger: Mapped[str] = mapped_column(String(16))
    scope: Mapped[list[str] | None] = mapped_column(ARRAY(String(32)))
    config_version: Mapped[str] = mapped_column(String(32))
    bias_label: Mapped[str | None] = mapped_column(String(10))
    regime: Mapped[str | None] = mapped_column(String(10))
    event_day: Mapped[bool] = mapped_column(Boolean, server_default="false")
    market: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12))
    candidates: Mapped[int] = mapped_column(Integer, server_default="0")
    cards: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    replay_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("replay.id", ondelete="CASCADE"))


class Candidate(Base):
    """Every evaluated ticker of a run, selected or not, with every veto result (HLD §5.4, §10.2)."""

    __tablename__ = "candidate"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("pipeline_run.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trading_day: Mapped[date] = mapped_column(Date)
    symbol: Mapped[str] = mapped_column(String(32))
    direction: Mapped[int] = mapped_column(SmallInteger)
    s: Mapped[float] = mapped_column(Float)
    s_raw: Mapped[float] = mapped_column(Float)
    t: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float | None] = mapped_column(Float)
    late: Mapped[bool] = mapped_column(Boolean)
    cluster_id: Mapped[int | None] = mapped_column(BigInteger)
    cluster_version: Mapped[int | None] = mapped_column(Integer)
    evidence_grade: Mapped[str | None] = mapped_column(String(1))
    reaction: Mapped[dict | None] = mapped_column(JSONB)
    regime: Mapped[str | None] = mapped_column(String(10))
    technicals: Mapped[dict | None] = mapped_column(JSONB)
    plan: Mapped[dict | None] = mapped_column(JSONB)
    veto_results: Mapped[list] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(14))
    reason: Mapped[str] = mapped_column(Text)
    rank: Mapped[int | None] = mapped_column(Integer)
    conviction: Mapped[str | None] = mapped_column(String(6))
    price: Mapped[float | None] = mapped_column(Float)
    selected: Mapped[bool] = mapped_column(Boolean)
    theoretical_outcome: Mapped[str | None] = mapped_column(String(12))
    theoretical_r: Mapped[float | None] = mapped_column(Float)
    tracked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replay_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("replay.id", ondelete="CASCADE"))
    shadow: Mapped[dict | None] = mapped_column(JSONB)  # plans both ways + outcomes (baselines)


class TradeCard(Base):
    """Everything needed to place the trade by hand (Spec v2 §11); every number is computed in code."""

    __tablename__ = "trade_card"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    candidate_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("candidate.id"), unique=True)
    trading_day: Mapped[date] = mapped_column(Date)
    symbol: Mapped[str] = mapped_column(String(32))
    direction: Mapped[int] = mapped_column(SmallInteger)
    setup: Mapped[str] = mapped_column(String(10))
    entry_low: Mapped[float] = mapped_column(Float)
    entry_high: Mapped[float] = mapped_column(Float)
    sl: Mapped[float] = mapped_column(Float)
    targets: Mapped[list[float]] = mapped_column(ARRAY(Float))  # TP1 (2R), then every 0.5R; equal parts
    targets_basis: Mapped[str] = mapped_column(String(24))  # what ended the ladder: "R2 at 3.2R" / "max 6"
    targets_hit: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    r: Mapped[float] = mapped_column(Float)
    qty: Mapped[int] = mapped_column(Integer)
    risk_amount: Mapped[float] = mapped_column(Float)
    risk_pct: Mapped[float] = mapped_column(Float)
    capital_free: Mapped[float | None] = mapped_column(Float)  # pool left when sized (None: no pool)
    # the sizing limit that set qty: risk / margin / liquidity / capital (None: cards before migration 0020)
    qty_capped_by: Mapped[str | None] = mapped_column(String(12))
    conviction: Mapped[str] = mapped_column(String(6))
    evidence_grade: Mapped[str | None] = mapped_column(String(1))
    s: Mapped[float] = mapped_column(Float)
    t: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)
    late: Mapped[bool] = mapped_column(Boolean)
    bias_label: Mapped[str | None] = mapped_column(String(10))
    regime: Mapped[str | None] = mapped_column(String(10))
    reaction_state: Mapped[str | None] = mapped_column(String(14))
    why: Mapped[str] = mapped_column(Text)
    why_source: Mapped[str] = mapped_column(String(10))
    cluster_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12))
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # entry opens: the close of the candle in progress at the card (None: cards before migration 0021)
    entry_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    force_exit_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    tradable_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # sent + trader p75 delay
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[float | None] = mapped_column(Float)
    theoretical_r: Mapped[float | None] = mapped_column(Float)
    # cancelled before the entry: trend_guard / trade_limit / capital (None: not cancelled, or before 0029)
    cancel_reason: Mapped[str | None] = mapped_column(String(12))
    # past the day's limits: tracked for the record only, never a trade (trade_limit / card_limit / capital)
    record_only: Mapped[str | None] = mapped_column(String(12))
    why_draft: Mapped[str | None] = mapped_column(Text)
    replay_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("replay.id", ondelete="CASCADE"))


class Setting(Base):
    """A trader setting from the dashboard (``learning.overrides.SETTINGS``), over the config file."""

    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SettingChange(Base):
    """Each change of a setting (``new`` None: back to the config file)."""

    __tablename__ = "setting_change"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    key: Mapped[str] = mapped_column(String(64))
    old: Mapped[Any | None] = mapped_column(JSONB)
    new: Mapped[Any | None] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(Text)


# -- Milestone 7: delivery (HLD §5.6, §7.3) -----------------------------------------------------------------


class CardEvent(Base):
    """Each status change of a card once, in market time (the lifecycle history)."""

    __tablename__ = "card_event"
    __table_args__ = (UniqueConstraint("card_id", "status", name="uq_card_event_status"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    card_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("trade_card.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12))
    price: Mapped[float | None] = mapped_column(Float)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Journal(Base):
    """What the trader did with a card: Taken / Skipped, and the fills read from Kite (read-only)."""

    __tablename__ = "journal"

    card_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trade_card.id", ondelete="CASCADE"), primary_key=True
    )
    taken: Mapped[bool | None] = mapped_column(Boolean)
    order_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    entry_fill_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    entry_fill: Mapped[float | None] = mapped_column(Float)
    entry_qty: Mapped[int | None] = mapped_column(Integer)
    exit_fill_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_fill: Mapped[float | None] = mapped_column(Float)
    exit_qty: Mapped[int | None] = mapped_column(Integer)
    exit_reason: Mapped[str | None] = mapped_column(String(16))
    pnl: Mapped[float | None] = mapped_column(Float)
    r_multiple: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(8), server_default="manual")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BrokerTrade(Base):
    """A fill read from the broker (never placed by TradePilot), matched to a card when it fits one."""

    __tablename__ = "broker_trade"

    broker: Mapped[str] = mapped_column(String(8), primary_key=True)
    trade_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(32))
    trading_day: Mapped[date] = mapped_column(Date)
    symbol: Mapped[str] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(4))
    qty: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Float)
    product: Mapped[str | None] = mapped_column(String(8))
    fill_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    order_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    card_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("trade_card.id", ondelete="SET NULL"))
    match: Mapped[str] = mapped_column(String(8), server_default="none")
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# -- Milestone 8: replay and metrics (HLD §10.2) -------------------------------------------------------------


class Replay(Base):
    """A pipeline replay over past days (Spec v2 §14.1): its runs, candidates and cards carry its id."""

    __tablename__ = "replay"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    start_day: Mapped[date] = mapped_column(Date)
    end_day: Mapped[date] = mapped_column(Date)
    config_version: Mapped[str] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    days_done: Mapped[int] = mapped_column(Integer, server_default="0")
    days_total: Mapped[int] = mapped_column(Integer, server_default="0")
    runs: Mapped[int] = mapped_column(Integer, server_default="0")
    cards: Mapped[int] = mapped_column(Integer, server_default="0")
    summary: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    overrides: Mapped[dict | None] = mapped_column(JSONB)  # learned overrides it ran with (M9b)


class StrategyState(Base):
    """Kill switch history (HLD §10.2): the latest row is the current state."""

    __tablename__ = "strategy_state"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paused: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text)
    rolling: Mapped[dict | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)


# -- Milestone 9: learning loop (HLD §10.3) ------------------------------------------------------------------

REVIEW_KINDS = ("loss", "win")


class CardReview(Base):
    """Root cause of a closed card: rule guess and LLM draft, then the trader's confirmed cause."""

    __tablename__ = "card_review"
    __table_args__ = (
        CheckConstraint(f"kind IN {REVIEW_KINDS}", name="ck_card_review_kind"),
        Index("ix_card_review_pending", "reviewed_at"),
    )

    card_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trade_card.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(4))
    outcome: Mapped[str] = mapped_column(String(12))
    theoretical_r: Mapped[float] = mapped_column(Float)
    facts: Mapped[dict] = mapped_column(JSONB)
    suggested: Mapped[str] = mapped_column(String(20))  # rule-based first guess
    llm_cause: Mapped[str | None] = mapped_column(String(20))
    llm_reason: Mapped[str | None] = mapped_column(Text)
    llm_status: Mapped[str] = mapped_column(String(12))  # ok / unchecked / failed / off / skipped
    cause: Mapped[str | None] = mapped_column(String(20))  # confirmed by the trader
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


MODEL_STATUSES = ("challenger", "champion", "retired", "rejected")


class ModelVersion(Base):
    """A proposed or approved change (HLD §10.3). v1 kind: config (learned overrides over the YAML file).
    At most one champion; with none, the file itself is the champion."""

    __tablename__ = "model_version"
    __table_args__ = (
        CheckConstraint(f"status IN {MODEL_STATUSES}", name="ck_model_version_status"),
        Index("uq_model_version_champion", "kind", unique=True, postgresql_where=text("status = 'champion'")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(12), server_default="config")
    overrides: Mapped[dict] = mapped_column(JSONB)
    base_version: Mapped[str] = mapped_column(String(32))  # file config it was proposed against
    status: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(8))  # manual / refit
    reason: Mapped[str] = mapped_column(Text)
    trained_from: Mapped[date | None] = mapped_column(Date)
    trained_to: Mapped[date | None] = mapped_column(Date)
    eval_metrics: Mapped[dict | None] = mapped_column(JSONB)  # refit report
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_note: Mapped[str | None] = mapped_column(Text)


class ChallengerRun(Base):
    """A challenger against the champion on the same recorded days: two replays, compared after costs."""

    __tablename__ = "challenger_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    challenger_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("model_version.id", ondelete="CASCADE"))
    champion_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("model_version.id", ondelete="SET NULL")
    )
    start_day: Mapped[date] = mapped_column(Date)
    end_day: Mapped[date] = mapped_column(Date)
    champion_replay_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("replay.id", ondelete="SET NULL")
    )
    challenger_replay_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("replay.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(10))  # running / done / failed
    champion_metrics: Mapped[dict | None] = mapped_column(JSONB)
    challenger_metrics: Mapped[dict | None] = mapped_column(JSONB)
    delta_r: Mapped[float | None] = mapped_column(Float)  # challenger minus champion expectancy
    eligible: Mapped[bool | None] = mapped_column(Boolean)
    reasons: Mapped[list | None] = mapped_column(JSONB)  # why it is (not) eligible
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# -- Milestone 10: evaluation set, evidence calibration, alpha decay (HLD §10.0, §10.2, §5.3.1) -------------

MATERIALITY_LABELS = ("low", "medium", "high")


class EvalLabel(Base):
    """One hand-labelled (cluster, stock) of the evaluation set: the truth the system is measured against.
    Labelled blind; when the label disagrees with the system's reading, it gets a second pass."""

    __tablename__ = "eval_label"
    __table_args__ = (
        UniqueConstraint("cluster_id", "symbol", name="uq_eval_label_cluster_symbol"),
        CheckConstraint("direction IN (-1, 0, 1)", name="ck_eval_label_direction"),
        CheckConstraint(f"materiality IN {MATERIALITY_LABELS}", name="ck_eval_label_materiality"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    cluster_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("event_cluster.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)  # the cluster version that was labelled
    symbol: Mapped[str] = mapped_column(String(32))  # the system's linked stock
    headline: Mapped[str] = mapped_column(Text)
    source_tier: Mapped[str] = mapped_column(String(12))
    direction: Mapped[int] = mapped_column(SmallInteger)
    event_type: Mapped[str] = mapped_column(String(24))
    materiality: Mapped[str] = mapped_column(String(6))
    true_symbol: Mapped[str | None] = mapped_column(String(32))  # None: no listed company is the subject
    notes: Mapped[str | None] = mapped_column(Text)
    labelled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    needs_second_pass: Mapped[bool] = mapped_column(Boolean, server_default="false")
    second_pass_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    changed_in_second_pass: Mapped[bool] = mapped_column(Boolean, server_default="false")


class EvidenceCalibration(Base):
    """Measured accuracy per cell on the labelled set (HLD §5.3.1); the latest build is what grades use."""

    __tablename__ = "evidence_calibration"
    __table_args__ = (Index("ix_evidence_calibration_built", "built_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    labels: Mapped[int] = mapped_column(Integer)  # size of the labelled set at build time
    source_tier: Mapped[str] = mapped_column(String(12))  # "*" = any
    event_type_origin: Mapped[str] = mapped_column(String(8))  # rule / llm / none / *
    model_agreement: Mapped[str] = mapped_column(String(5))  # yes / no / none / *
    n_items: Mapped[int] = mapped_column(Integer)
    n_direction: Mapped[int] = mapped_column(Integer)  # items with a non-neutral label
    direction_acc: Mapped[float | None] = mapped_column(Float)
    event_type_acc: Mapped[float | None] = mapped_column(Float)
    entity_acc: Mapped[float | None] = mapped_column(Float)


class AlphaDecayResult(Base):
    """How much of an event type's move is left after each entry delay (HLD §10.0), one row per cell."""

    __tablename__ = "alpha_decay_result"
    __table_args__ = (Index("ix_alpha_decay_month", "month"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    month: Mapped[str] = mapped_column(String(7))  # YYYY-MM studied
    event_type: Mapped[str] = mapped_column(String(24))
    source_tier: Mapped[str] = mapped_column(String(12))  # "*" = all tiers
    entry_delay_s: Mapped[int] = mapped_column(Integer)
    n_events: Mapped[int] = mapped_column(Integer)
    mean_abnormal_pct: Mapped[float | None] = mapped_column(Float)  # left to the horizon, net of Nifty
    mean_total_pct: Mapped[float | None] = mapped_column(Float)  # from publication to the horizon
    share_of_move_left: Mapped[float | None] = mapped_column(Float)
