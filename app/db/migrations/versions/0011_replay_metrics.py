"""Replay and metrics (milestone 8): replay jobs, replay isolation, shadow plans, kill-switch state.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "replay",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("start_day", sa.Date, nullable=False),
        sa.Column("end_day", sa.Date, nullable=False),
        sa.Column("config_version", sa.String(32), nullable=False),
        sa.Column("note", sa.Text),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("days_done", sa.Integer, server_default="0", nullable=False),
        sa.Column("days_total", sa.Integer, server_default="0", nullable=False),
        sa.Column("runs", sa.Integer, server_default="0", nullable=False),
        sa.Column("cards", sa.Integer, server_default="0", nullable=False),
        sa.Column("summary", JSONB),
        sa.Column("error", sa.Text),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed', 'cancelled')", name="ck_replay_status"
        ),
    )
    # a replay's runs, candidates and cards live beside the live ones, told apart by replay_id (null = live)
    for table in ("pipeline_run", "candidate", "trade_card"):
        op.add_column(
            table, sa.Column("replay_id", sa.BigInteger, sa.ForeignKey("replay.id", ondelete="CASCADE"))
        )
    op.create_index("ix_pipeline_run_day_replay", "pipeline_run", ["trading_day", "replay_id"])
    op.create_index("ix_candidate_day_replay", "candidate", ["trading_day", "replay_id"])
    op.create_index("ix_trade_card_day_replay", "trade_card", ["trading_day", "replay_id"])
    # plans for both directions and their outcomes, for the baselines and alternative scorers (HLD §10.2)
    op.add_column("candidate", sa.Column("shadow", JSONB))
    op.create_table(
        "strategy_state",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paused", sa.Boolean, nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("rolling", JSONB),
        sa.Column("note", sa.Text),  # the trader's review note on resume
    )


def downgrade() -> None:
    op.drop_table("strategy_state")
    op.drop_column("candidate", "shadow")
    op.drop_index("ix_trade_card_day_replay", "trade_card")
    op.drop_index("ix_candidate_day_replay", "candidate")
    op.drop_index("ix_pipeline_run_day_replay", "pipeline_run")
    for table in ("pipeline_run", "candidate", "trade_card"):
        op.drop_column(table, "replay_id")
    op.drop_table("replay")
