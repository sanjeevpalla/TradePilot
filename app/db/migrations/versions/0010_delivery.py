"""Delivery (milestone 7): card lifecycle history, journal, broker trades.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

STATUSES = "'new', 'triggered', 'tp1', 'tp2', 'sl', 'break_even', 'expired', 'force_exit'"


def upgrade() -> None:
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.execute(
        "UPDATE trade_card SET status = 'new' WHERE status = 'skipped'"
    )  # taken/skipped is the journal's
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({STATUSES})")
    for col in ("triggered_at", "closed_at"):
        op.add_column("trade_card", sa.Column(col, sa.DateTime(timezone=True)))
    op.add_column("trade_card", sa.Column("exit_price", sa.Float))
    op.add_column("trade_card", sa.Column("theoretical_r", sa.Float))
    op.add_column("trade_card", sa.Column("why_draft", sa.Text))  # an LLM sentence rejected by grounding
    op.add_column("candidate", sa.Column("tracked_at", sa.DateTime(timezone=True)))

    op.create_table(
        "card_event",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "card_id", sa.BigInteger, sa.ForeignKey("trade_card.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),  # market time of the change
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("price", sa.Float),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("card_id", "status", name="uq_card_event_status"),
    )
    op.create_table(
        "journal",
        sa.Column(
            "card_id", sa.BigInteger, sa.ForeignKey("trade_card.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("taken", sa.Boolean),  # null = not marked yet
        sa.Column("order_ts", sa.DateTime(timezone=True)),
        sa.Column("entry_fill_ts", sa.DateTime(timezone=True)),
        sa.Column("entry_fill", sa.Float),
        sa.Column("entry_qty", sa.Integer),
        sa.Column("exit_fill_ts", sa.DateTime(timezone=True)),
        sa.Column("exit_fill", sa.Float),
        sa.Column("exit_qty", sa.Integer),
        sa.Column("exit_reason", sa.String(16)),
        sa.Column("pnl", sa.Float),
        sa.Column("r_multiple", sa.Float),
        sa.Column("notes", sa.Text),
        sa.Column("source", sa.String(8), nullable=False, server_default="manual"),  # manual / kite
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "broker_trade",
        sa.Column("broker", sa.String(8), primary_key=True),
        sa.Column("trade_id", sa.String(32), primary_key=True),
        sa.Column("order_id", sa.String(32), nullable=False),
        sa.Column("trading_day", sa.Date, nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(4), nullable=False),  # BUY / SELL
        sa.Column("qty", sa.Integer, nullable=False),
        sa.Column("price", sa.Float, nullable=False),
        sa.Column("product", sa.String(8)),
        sa.Column("fill_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("order_ts", sa.DateTime(timezone=True)),
        sa.Column("card_id", sa.BigInteger, sa.ForeignKey("trade_card.id", ondelete="SET NULL")),
        sa.Column(
            "match", sa.String(8), nullable=False, server_default="none"
        ),  # auto / linked / manual / none
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_broker_trade_day", "broker_trade", ["trading_day"])


def downgrade() -> None:
    op.drop_index("ix_broker_trade_day", table_name="broker_trade")
    op.drop_table("broker_trade")
    op.drop_table("journal")
    op.drop_table("card_event")
    op.drop_column("candidate", "tracked_at")
    for col in ("why_draft", "theoretical_r", "exit_price", "closed_at", "triggered_at"):
        op.drop_column("trade_card", col)
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    old = STATUSES.replace("'break_even'", "'skipped'")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({old})")
