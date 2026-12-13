"""Researcher (milestone 5): research queue on event_cluster, version stage, llm_call store.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # gatekeeper = written by dedup (assessment carried from the previous version); research = Researcher
    op.add_column(
        "event_cluster_version",
        sa.Column("stage", sa.String(10), nullable=False, server_default="gatekeeper"),
    )
    op.add_column(
        "event_cluster",
        sa.Column("research_pending", sa.Boolean, nullable=False, server_default="false"),
    )
    op.execute("UPDATE event_cluster SET research_pending = true")  # existing clusters get assessed once
    op.execute(
        "CREATE INDEX ix_event_cluster_research_pending ON event_cluster (first_available_at) "
        "WHERE research_pending"
    )

    op.create_table(
        "llm_call",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("task", sa.String(32), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("prompt_version", sa.String(16), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("input", JSONB, nullable=False),
        sa.Column("output", JSONB),
        sa.Column("status", sa.String(12), nullable=False),  # ok / error / timeout / refusal / invalid
        sa.Column("error", sa.Text),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("cost_usd", sa.Float),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "status IN ('ok', 'error', 'timeout', 'refusal', 'invalid')", name="ck_llm_call_status"
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_llm_call_reuse ON llm_call (task, model, prompt_version, input_hash) "
        "WHERE status = 'ok'"
    )
    op.create_index("ix_llm_call_ts", "llm_call", ["ts"])


def downgrade() -> None:
    op.drop_index("ix_llm_call_ts", table_name="llm_call")
    op.execute("DROP INDEX IF EXISTS ux_llm_call_reuse")
    op.drop_table("llm_call")
    op.execute("DROP INDEX IF EXISTS ix_event_cluster_research_pending")
    op.drop_column("event_cluster", "research_pending")
    op.drop_column("event_cluster_version", "stage")
