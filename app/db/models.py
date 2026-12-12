"""ORM models for milestone 1: recording (HLD §5.1.5, §5.1.6, §8.2).

Only repositories (app/db/repos) issue queries against these tables.
"""

from __future__ import annotations

from datetime import date, datetime, time

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TS_QUALITIES = ("exchange_exact", "feed", "inferred", "backfill_assumed")
EMBEDDING_DIM = 384  # bge-small / e5-small (HLD §14)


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
