"""Quarterly results from NSE's integrated filing XBRL (HLD §5.3.1), one row per filing.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "financial_result",
        sa.Column("xbrl_url", sa.Text, primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("period_start", sa.Date, nullable=False),
        sa.Column("period_end", sa.Date, nullable=False),
        sa.Column("basis", sa.String(12), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("audited", sa.Boolean, nullable=False),
        sa.Column("revision", sa.Boolean, nullable=False),
        sa.Column("values", JSONB, nullable=False),
        sa.Column("seq_id", sa.String(24)),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_assumed", sa.Boolean, nullable=False),
    )
    op.create_index("ix_financial_result_symbol_end", "financial_result", ["symbol", "period_end"])


def downgrade() -> None:
    op.drop_table("financial_result")
