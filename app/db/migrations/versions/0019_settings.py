"""Trader settings from the dashboard: current values over the config file, and every change.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "setting",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", JSONB, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "setting_change",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("old", JSONB),
        sa.Column("new", JSONB),
        sa.Column("note", sa.Text, nullable=False),
    )
    op.create_index("ix_setting_change_ts", "setting_change", ["ts"])


def downgrade() -> None:
    op.drop_table("setting_change")
    op.drop_table("setting")
