"""Price bands (circuit limits) per stock, recorded when they change (veto 7).

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "price_band",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("lower", sa.Float, nullable=False),
        sa.Column("upper", sa.Float, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("price_band")
