"""Latency budget and realistic fills (HLD §10.0): trade_card.tradable_from and the "missed" status.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

TPS = ", ".join(f"'tp{i}'" for i in range(1, 10))
OLD = f"'new', 'triggered', {TPS}, 'target', 'sl', 'break_even', 'trail_stop', 'expired', 'force_exit'"
NEW = OLD.replace("'expired'", "'expired', 'missed'")


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("tradable_from", sa.DateTime(timezone=True)))
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({NEW})")


def downgrade() -> None:
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.execute("UPDATE trade_card SET status = 'expired' WHERE status = 'missed'")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({OLD})")
    op.drop_column("trade_card", "tradable_from")
