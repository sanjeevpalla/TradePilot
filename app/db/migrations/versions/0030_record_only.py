"""A card past the day's limits, issued and tracked for the record only: trade_limit / card_limit / capital.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-21
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("record_only", sa.String(12)))


def downgrade() -> None:
    op.drop_column("trade_card", "record_only")
