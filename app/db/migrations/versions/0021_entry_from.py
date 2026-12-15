"""Trade card: the time its entry opens (the close of the candle in progress when it was issued).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("entry_from", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("trade_card", "entry_from")
