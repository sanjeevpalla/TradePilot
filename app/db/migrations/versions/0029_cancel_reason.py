"""Why a card was cancelled before its entry: trend_guard / trade_limit / capital (HLD §5.6).

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-21
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("cancel_reason", sa.String(12)))


def downgrade() -> None:
    op.drop_column("trade_card", "cancel_reason")
