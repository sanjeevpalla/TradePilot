"""Trade card status "cancelled": still waiting when the day's last allowed trade (max_taken) filled.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-15
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

TPS = ", ".join(f"'tp{i}'" for i in range(1, 10))
OLD = (
    f"'new', 'triggered', {TPS}, 'target', 'sl', 'break_even', 'trail_stop', 'expired', 'missed', "
    "'force_exit'"
)
NEW = OLD.replace("'missed'", "'missed', 'cancelled'")


def upgrade() -> None:
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({NEW})")


def downgrade() -> None:
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.execute("UPDATE trade_card SET status = 'expired' WHERE status = 'cancelled'")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({OLD})")
