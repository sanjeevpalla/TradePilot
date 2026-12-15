"""NSE symbol changes (symbolchange.csv), applied to the market-history tables.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "symbol_change",
        sa.Column("old_symbol", sa.String(32), primary_key=True),
        sa.Column("effective", sa.Date, primary_key=True),
        sa.Column("new_symbol", sa.String(32), nullable=False),
        sa.Column("company", sa.Text),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("symbol_change")
