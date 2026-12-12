"""Milestone 1: recording tables with the point-in-time model.

Revision ID: 0001
Revises:
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "config_version",
        sa.Column("version", sa.String(32), primary_key=True),
        sa.Column("yaml", sa.Text, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "instrument",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("token", sa.BigInteger),
        sa.Column("fyers_symbol", sa.String(64)),
        sa.Column("isin", sa.String(12), index=True),
        sa.Column("name", sa.Text),
        sa.Column("aliases", JSONB),
        sa.Column("sector", sa.String(64)),
        sa.Column("sector_index", sa.String(64)),
        sa.Column("lot_size", sa.Integer),
        sa.Column("fo_eligible", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("updated_at", TSZ, server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "trading_calendar",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("segment", sa.String(8), primary_key=True),
        sa.Column("is_holiday", sa.Boolean, nullable=False),
        sa.Column("session_type", sa.String(16), nullable=False, server_default="normal"),
        sa.Column("open_time", sa.Time),
        sa.Column("close_time", sa.Time),
        sa.Column("description", sa.Text),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
    )

    op.create_table(
        "news_item",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("source_type", sa.String(16), nullable=False),
        sa.Column("publisher", sa.String(64)),
        sa.Column("source_uid", sa.Text, nullable=False),
        sa.Column("source_category", sa.Text),
        sa.Column("url", sa.Text),
        sa.Column("headline", sa.Text, nullable=False),
        sa.Column("body", sa.Text),
        sa.Column("symbol", sa.String(32)),
        sa.Column("isin", sa.String(12)),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("published_at", TSZ, nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.Column("processed_at", TSZ),
        sa.Column("available_at", TSZ),
        sa.Column("ts_quality", sa.String(20), nullable=False),
        sa.Column("cluster_id", sa.BigInteger),
        sa.Column("embedding", Vector(384)),
        sa.Column("raw", JSONB, nullable=False),
        sa.UniqueConstraint("source", "source_uid", name="uq_news_item_source_uid"),
        sa.CheckConstraint(
            "ts_quality IN ('exchange_exact', 'feed', 'inferred', 'backfill_assumed')",
            name="ck_news_item_ts_quality",
        ),
    )
    op.create_index("ix_news_item_fetched_at", "news_item", ["fetched_at"])
    op.create_index("ix_news_item_available_at", "news_item", ["available_at"])
    op.create_index("ix_news_item_symbol_published", "news_item", ["symbol", "published_at"])
    op.create_index("ix_news_item_content_hash", "news_item", ["content_hash"])
    op.execute("CREATE INDEX ix_news_item_embedding ON news_item USING hnsw (embedding vector_cosine_ops)")

    op.create_table(
        "candle",
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("interval", sa.String(8), nullable=False),
        sa.Column("ts", TSZ, nullable=False),
        sa.Column("o", sa.Float, nullable=False),
        sa.Column("h", sa.Float, nullable=False),
        sa.Column("l", sa.Float, nullable=False),
        sa.Column("c", sa.Float, nullable=False),
        sa.Column("volume", sa.BigInteger, nullable=False),
        sa.Column("oi", sa.BigInteger),
        sa.Column("source", sa.String(16), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "interval", "ts"),
    )
    op.execute("SELECT create_hypertable('candle', 'ts', chunk_time_interval => INTERVAL '7 days')")
    op.execute(
        "ALTER TABLE candle SET (timescaledb.compress, "
        "timescaledb.compress_segmentby = 'symbol, interval', timescaledb.compress_orderby = 'ts')"
    )
    op.execute("SELECT add_compression_policy('candle', INTERVAL '7 days')")


def downgrade() -> None:
    op.drop_table("candle")
    op.drop_table("news_item")
    op.drop_table("trading_calendar")
    op.drop_table("instrument")
    op.drop_table("config_version")
