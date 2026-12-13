"""Global Analyst (milestone 5c): market_bias, one append-only row per run.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "market_bias",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),  # run time = available_at
        sa.Column("trading_day", sa.Date, nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),  # schedule HH:MM / macro / manual
        sa.Column("score", sa.Float, nullable=False),
        sa.Column("label", sa.String(10), nullable=False),
        sa.Column("risk_off", sa.Boolean, nullable=False),
        sa.Column("risk_off_reasons", ARRAY(sa.Text), nullable=False),
        sa.Column("inputs", JSONB, nullable=False),
        sa.Column("missing", ARRAY(sa.Text), nullable=False),
        sa.Column("geo", JSONB),  # flag_geo_risk result, or null when the LLM was unavailable
        sa.Column("geo_available", sa.Boolean, nullable=False),
        sa.Column("config_version", sa.String(32), nullable=False),
        sa.CheckConstraint(
            "label IN ('bullish', 'neutral', 'bearish', 'risk_off')", name="ck_market_bias_label"
        ),
    )
    op.create_index("ix_market_bias_day_ts", "market_bias", ["trading_day", "ts"])


def downgrade() -> None:
    op.drop_index("ix_market_bias_day_ts", table_name="market_bias")
    op.drop_table("market_bias")
