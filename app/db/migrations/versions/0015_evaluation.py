"""Evaluation set, evidence calibration and alpha decay (HLD §10.0, §10.2, §5.3.1).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eval_label",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("cluster_id", sa.BigInteger, sa.ForeignKey("event_cluster.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("headline", sa.Text, nullable=False),
        sa.Column("source_tier", sa.String(12), nullable=False),
        sa.Column("direction", sa.SmallInteger, nullable=False),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("materiality", sa.String(6), nullable=False),
        sa.Column("true_symbol", sa.String(32)),
        sa.Column("notes", sa.Text),
        sa.Column("labelled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("needs_second_pass", sa.Boolean, server_default="false", nullable=False),
        sa.Column("second_pass_at", sa.DateTime(timezone=True)),
        sa.Column("changed_in_second_pass", sa.Boolean, server_default="false", nullable=False),
        sa.UniqueConstraint("cluster_id", "symbol", name="uq_eval_label_cluster_symbol"),
        sa.CheckConstraint("direction IN (-1, 0, 1)", name="ck_eval_label_direction"),
        sa.CheckConstraint("materiality IN ('low', 'medium', 'high')", name="ck_eval_label_materiality"),
    )  # fmt: skip
    op.create_table(
        "evidence_calibration",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("labels", sa.Integer, nullable=False),
        sa.Column("source_tier", sa.String(12), nullable=False),
        sa.Column("event_type_origin", sa.String(8), nullable=False),
        sa.Column("model_agreement", sa.String(5), nullable=False),
        sa.Column("n_items", sa.Integer, nullable=False),
        sa.Column("n_direction", sa.Integer, nullable=False),
        sa.Column("direction_acc", sa.Float),
        sa.Column("event_type_acc", sa.Float),
        sa.Column("entity_acc", sa.Float),
    )
    op.create_index("ix_evidence_calibration_built", "evidence_calibration", ["built_at"])
    op.create_table(
        "alpha_decay_result",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("run_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("source_tier", sa.String(12), nullable=False),
        sa.Column("entry_delay_s", sa.Integer, nullable=False),
        sa.Column("n_events", sa.Integer, nullable=False),
        sa.Column("mean_abnormal_pct", sa.Float),
        sa.Column("mean_total_pct", sa.Float),
        sa.Column("share_of_move_left", sa.Float),
    )
    op.create_index("ix_alpha_decay_month", "alpha_decay_result", ["month"])


def downgrade() -> None:
    op.drop_table("alpha_decay_result")
    op.drop_table("evidence_calibration")
    op.drop_table("eval_label")
