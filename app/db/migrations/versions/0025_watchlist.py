"""Pre-market watchlist (HLD §7.1): the day's top stocks by |S| at 09:05, with the bias in force.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "watchlist",
        sa.Column("trading_day", sa.Date, primary_key=True),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bias_label", sa.String(16)),
        sa.Column("no_trade", sa.Boolean, nullable=False),
        sa.Column("items", JSONB, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("watchlist")
