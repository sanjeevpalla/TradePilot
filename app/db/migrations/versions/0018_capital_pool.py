"""Capital pool: the pool left when a card was sized.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("capital_free", sa.Float))


def downgrade() -> None:
    op.drop_column("trade_card", "capital_free")
