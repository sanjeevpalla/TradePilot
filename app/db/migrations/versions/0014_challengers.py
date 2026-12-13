"""Champion and challenger (HLD §10.3): learned config overrides, paired replays, approval and rollback.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("replay", sa.Column("overrides", JSONB))
    op.create_table(
        "model_version",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(12), server_default="config", nullable=False),
        sa.Column("overrides", JSONB, nullable=False),
        sa.Column("base_version", sa.String(32), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("trained_from", sa.Date),
        sa.Column("trained_to", sa.Date),
        sa.Column("eval_metrics", JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_note", sa.Text),
        sa.CheckConstraint(
            "status IN ('challenger', 'champion', 'retired', 'rejected')", name="ck_model_version_status"
        ),
    )
    op.create_index(
        "uq_model_version_champion", "model_version", ["kind"], unique=True,
        postgresql_where=sa.text("status = 'champion'"),
    )  # fmt: skip
    op.create_table(
        "challenger_run",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("challenger_id", sa.BigInteger, sa.ForeignKey("model_version.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("champion_id", sa.BigInteger, sa.ForeignKey("model_version.id", ondelete="SET NULL")),
        sa.Column("start_day", sa.Date, nullable=False),
        sa.Column("end_day", sa.Date, nullable=False),
        sa.Column("champion_replay_id", sa.BigInteger, sa.ForeignKey("replay.id", ondelete="SET NULL")),
        sa.Column("challenger_replay_id", sa.BigInteger, sa.ForeignKey("replay.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("champion_metrics", JSONB),
        sa.Column("challenger_metrics", JSONB),
        sa.Column("delta_r", sa.Float),
        sa.Column("eligible", sa.Boolean),
        sa.Column("reasons", JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )  # fmt: skip
    op.create_index("ix_challenger_run_challenger", "challenger_run", ["challenger_id"])


def downgrade() -> None:
    op.drop_table("challenger_run")
    op.drop_table("model_version")
    op.drop_column("replay", "overrides")
