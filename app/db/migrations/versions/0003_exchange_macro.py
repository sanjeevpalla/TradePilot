"""Milestone 3: exchange data, derivatives and macro tables.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TSZ = sa.DateTime(timezone=True)


def _fetched():
    return sa.Column("fetched_at", TSZ, nullable=False)


def upgrade() -> None:
    op.create_table(
        "fo_ban",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        _fetched(),
    )
    op.create_table(
        "mwpl",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("mwpl", sa.BigInteger, nullable=False),
        sa.Column("open_interest", sa.BigInteger, nullable=False),
        sa.Column("fut_eq_oi", sa.Float, nullable=False),
        sa.Column("mwpl_pct", sa.Float, nullable=False),
        sa.Column("limit_next_day", sa.Text),
        _fetched(),
    )
    op.create_table(
        "surveillance",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("list", sa.String(16), primary_key=True),
        sa.Column("code", sa.Text, primary_key=True),
        sa.Column("stage", sa.String(32)),
        sa.Column("description", sa.Text),
        _fetched(),
    )
    op.create_table(
        "corporate_event",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(32), nullable=False, index=True),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("event_date", sa.Date, nullable=False, index=True),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("first_seen_at", TSZ, nullable=False),
        sa.UniqueConstraint("symbol", "event_date", "purpose", name="uq_corporate_event"),
    )
    op.create_table(
        "corporate_action",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("symbol", sa.String(32), nullable=False, index=True),
        sa.Column("ex_date", sa.Date, index=True),
        sa.Column("record_date", sa.Date),
        sa.Column("action_type", sa.String(16), nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("ratio", sa.String(32)),
        sa.Column("amount", sa.Float),
        sa.Column("adjustment_factor", sa.Float),
        sa.Column("first_seen_at", TSZ, nullable=False),
        sa.Column("raw", JSONB, nullable=False),
        sa.UniqueConstraint("symbol", "ex_date", "subject", name="uq_corporate_action"),
    )
    op.create_table(
        "index_constituent",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("index_symbol", sa.String(32), primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("industry", sa.String(64)),
        _fetched(),
    )
    op.create_table(
        "eq_bhavcopy",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("series", sa.String(4), primary_key=True),
        *[
            sa.Column(c, sa.Float)
            for c in ("prev_close", "open", "high", "low", "last", "close", "avg_price")
        ],
        sa.Column("volume", sa.BigInteger),
        sa.Column("turnover_lacs", sa.Float),
        sa.Column("trades", sa.BigInteger),
        sa.Column("deliv_qty", sa.BigInteger),
        sa.Column("deliv_pct", sa.Float),
        _fetched(),
    )
    op.create_table(
        "fo_bhavcopy",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("instrument", sa.String(8), primary_key=True),
        sa.Column("expiry", sa.Date, primary_key=True),
        *[sa.Column(c, sa.Float) for c in ("close", "settle", "underlying_close")],
        *[
            sa.Column(c, sa.BigInteger)
            for c in (
                "oi",
                "chg_oi",
                "volume",
                "ce_oi",
                "pe_oi",
                "ce_chg_oi",
                "pe_chg_oi",
                "ce_volume",
                "pe_volume",
            )
        ],
        _fetched(),
    )
    op.create_table(
        "participant_oi",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("participant", sa.String(16), primary_key=True),
        sa.Column("segment", sa.String(32), primary_key=True),
        sa.Column("long_contracts", sa.BigInteger, nullable=False),
        sa.Column("short_contracts", sa.BigInteger, nullable=False),
        _fetched(),
    )
    op.create_table(
        "oi_snapshot",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("expiry", sa.Date, primary_key=True),
        sa.Column("strike", sa.Float, primary_key=True),
        sa.Column("ts", TSZ, primary_key=True),
        sa.Column("underlying_value", sa.Float),
        *[
            sa.Column(f"{side}_{c}", t)
            for side in ("ce", "pe")
            for c, t in (
                ("oi", sa.BigInteger),
                ("chg_oi", sa.BigInteger),
                ("volume", sa.BigInteger),
                ("iv", sa.Float),
                ("ltp", sa.Float),
            )
        ],
        _fetched(),
    )
    op.execute("SELECT create_hypertable('oi_snapshot', 'ts', chunk_time_interval => INTERVAL '1 day')")
    op.execute(
        "ALTER TABLE oi_snapshot SET (timescaledb.compress, "
        "timescaledb.compress_segmentby = 'symbol, expiry', timescaledb.compress_orderby = 'ts, strike')"
    )
    op.execute("SELECT add_compression_policy('oi_snapshot', INTERVAL '3 days')")

    op.create_table(
        "macro_snapshot",
        sa.Column("instrument", sa.String(32), primary_key=True),
        sa.Column("ts", TSZ, primary_key=True),
        sa.Column("value", sa.Float, nullable=False),
        sa.Column("change_pct", sa.Float),
        sa.Column("source", sa.String(32), nullable=False),
        _fetched(),
        sa.Column("meta", JSONB),
    )
    op.execute("SELECT create_hypertable('macro_snapshot', 'ts', chunk_time_interval => INTERVAL '90 days')")
    op.create_index("ix_macro_snapshot_fetched", "macro_snapshot", ["fetched_at"])


def downgrade() -> None:
    for t in (
        "macro_snapshot",
        "oi_snapshot",
        "participant_oi",
        "fo_bhavcopy",
        "eq_bhavcopy",
        "index_constituent",
        "corporate_action",
        "corporate_event",
        "surveillance",
        "mwpl",
        "fo_ban",
    ):
        op.drop_table(t)
