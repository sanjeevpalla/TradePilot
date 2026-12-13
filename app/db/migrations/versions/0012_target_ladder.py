"""Target ladder: TP1 at 2R then every 0.5R, equal parts, trailing stop (replaces fixed TP1 / TP2).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TPS = ", ".join(f"'tp{i}'" for i in range(1, 10))
NEW = f"'new', 'triggered', {TPS}, 'target', 'sl', 'break_even', 'trail_stop', 'expired', 'force_exit'"
OLD = "'new', 'triggered', 'tp1', 'tp2', 'sl', 'break_even', 'expired', 'force_exit'"


def upgrade() -> None:
    op.add_column("trade_card", sa.Column("targets", ARRAY(sa.Float)))
    op.add_column("trade_card", sa.Column("targets_basis", sa.String(24)))
    op.add_column("trade_card", sa.Column("targets_hit", sa.SmallInteger, server_default="0", nullable=False))
    op.execute("UPDATE trade_card SET targets = ARRAY[tp1, tp2], targets_basis = tp2_basis")
    op.execute(
        "UPDATE trade_card SET targets_hit = CASE status WHEN 'tp1' THEN 1 WHEN 'tp2' THEN 2 "
        "WHEN 'break_even' THEN 1 ELSE 0 END"
    )
    op.alter_column("trade_card", "targets", nullable=False)
    op.alter_column("trade_card", "targets_basis", nullable=False)
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.execute("UPDATE trade_card SET status = 'target' WHERE status = 'tp2'")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({NEW})")
    for col in ("tp1", "tp2", "tp2_basis"):
        op.drop_column("trade_card", col)
    op.alter_column("candidate", "theoretical_outcome", type_=sa.String(12))


def downgrade() -> None:
    op.add_column("trade_card", sa.Column("tp1", sa.Float))
    op.add_column("trade_card", sa.Column("tp2", sa.Float))
    op.add_column("trade_card", sa.Column("tp2_basis", sa.String(12)))
    op.execute(
        "UPDATE trade_card SET tp1 = targets[1], tp2 = targets[array_length(targets, 1)], "
        "tp2_basis = left(targets_basis, 12)"
    )
    op.drop_constraint("ck_trade_card_status", "trade_card", type_="check")
    op.execute("UPDATE trade_card SET status = 'tp2' WHERE status = 'target'")
    op.execute("UPDATE trade_card SET status = 'tp1' WHERE status LIKE 'tp%' AND status <> 'tp2'")
    op.execute("UPDATE trade_card SET status = 'break_even' WHERE status = 'trail_stop'")
    op.create_check_constraint("ck_trade_card_status", "trade_card", f"status IN ({OLD})")
    for col in ("targets", "targets_basis", "targets_hit"):
        op.drop_column("trade_card", col)
