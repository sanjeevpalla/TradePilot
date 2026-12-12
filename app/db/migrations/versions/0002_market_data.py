"""Milestone 2: market data reference tables and broker sessions.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column(
        "instrument", sa.Column("instrument_type", sa.String(8), nullable=False, server_default="EQ")
    )
    op.add_column("instrument", sa.Column("exchange", sa.String(8), nullable=False, server_default="NSE"))
    op.add_column("instrument", sa.Column("underlying", sa.String(32)))
    op.add_column("instrument", sa.Column("expiry", sa.Date))
    op.add_column("instrument", sa.Column("tick_size", sa.Float))
    op.add_column("instrument", sa.Column("exchange_token", sa.BigInteger))
    op.create_index("ix_instrument_token", "instrument", ["token"])

    op.create_table(
        "universe",
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("future_symbol", sa.String(32)),
        sa.Column("adv_cr", sa.Float),
        sa.Column("in_ban", sa.Boolean),
        sa.Column("mwpl_pct", sa.Float),
        sa.Column("asm_stage", sa.String(16)),
        sa.Column("gsm_stage", sa.String(16)),
    )

    op.create_table(
        "broker_session",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("broker", sa.String(16), nullable=False, index=True),
        sa.Column("user_id", sa.String(64)),
        sa.Column("access_token_enc", sa.Text, nullable=False),
        sa.Column("obtained_at", TSZ, nullable=False),
        sa.Column("expires_at", TSZ, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("broker_session")
    op.drop_table("universe")
    op.drop_index("ix_instrument_token", "instrument")
    for c in ("exchange_token", "tick_size", "expiry", "underlying", "exchange", "instrument_type"):
        op.drop_column("instrument", c)
