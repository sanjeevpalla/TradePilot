"""Trade card: the sizing limit that set the quantity.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("qty_capped_by", sa.String(12)))


def downgrade() -> None:
    op.drop_column("trade_card", "qty_capped_by")
