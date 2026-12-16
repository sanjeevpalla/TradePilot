"""Broker token check (HLD §11, §12): when a stored token was last checked, and whether the broker refused it.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("broker_session", sa.Column("checked_at", sa.DateTime(timezone=True)))
    op.add_column("broker_session", sa.Column("rejected_at", sa.DateTime(timezone=True)))
    op.add_column("broker_session", sa.Column("check_detail", sa.Text))


def downgrade() -> None:
    for col in ("check_detail", "rejected_at", "checked_at"):
        op.drop_column("broker_session", col)
