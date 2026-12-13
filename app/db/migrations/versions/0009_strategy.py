"""Strategy layer (milestone 6): pipeline_run, candidate, trade_card.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_run",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),  # = as_of: every read is cut here
        sa.Column("trading_day", sa.Date, nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),  # candle_close / new_cluster / manual / replay
        sa.Column("scope", ARRAY(sa.String(32))),  # new_cluster: the affected tickers; null = universe
        sa.Column("config_version", sa.String(32), nullable=False),
        sa.Column("bias_label", sa.String(10)),
        sa.Column("regime", sa.String(10)),
        sa.Column("event_day", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("market", JSONB),  # bias id, regime detail, Nifty ADX, first-hour range, day state
        sa.Column("status", sa.String(12), nullable=False),  # running / done / failed
        sa.Column("candidates", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cards", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error", sa.Text),
        sa.Column("duration_ms", sa.Integer),
        sa.CheckConstraint("status IN ('running', 'done', 'failed')", name="ck_pipeline_run_status"),
    )
    op.create_index("ix_pipeline_run_day_ts", "pipeline_run", ["trading_day", "ts"])
    op.create_table(
        "candidate",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column(
            "run_id", sa.BigInteger, sa.ForeignKey("pipeline_run.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trading_day", sa.Date, nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("direction", sa.SmallInteger, nullable=False),
        sa.Column("s", sa.Float, nullable=False),
        sa.Column("s_raw", sa.Float, nullable=False),
        sa.Column("t", sa.Float),
        sa.Column("score", sa.Float),
        sa.Column("late", sa.Boolean, nullable=False),
        sa.Column("cluster_id", sa.BigInteger),
        sa.Column("cluster_version", sa.Integer),
        sa.Column("evidence_grade", sa.String(1)),
        sa.Column("reaction", JSONB),  # features and state (HLD §5.3.2)
        sa.Column("regime", sa.String(10)),
        sa.Column("technicals", JSONB),
        sa.Column("plan", JSONB),
        sa.Column("veto_results", JSONB, nullable=False),
        sa.Column("status", sa.String(14), nullable=False),  # card / vetoed / not_selected / no_technicals
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("rank", sa.Integer),
        sa.Column("conviction", sa.String(6)),
        sa.Column("price", sa.Float),
        sa.Column("selected", sa.Boolean, nullable=False),
        sa.Column("theoretical_outcome", sa.String(10)),  # filled by the card tracker (milestone 7)
        sa.Column("theoretical_r", sa.Float),
    )
    op.create_index("ix_candidate_day_symbol", "candidate", ["trading_day", "symbol"])
    op.create_index("ix_candidate_run", "candidate", ["run_id"])
    op.create_table(
        "trade_card",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("candidate_id", sa.BigInteger, sa.ForeignKey("candidate.id"), nullable=False, unique=True),
        sa.Column("trading_day", sa.Date, nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("direction", sa.SmallInteger, nullable=False),
        sa.Column("setup", sa.String(10), nullable=False),
        sa.Column("entry_low", sa.Float, nullable=False),
        sa.Column("entry_high", sa.Float, nullable=False),
        sa.Column("sl", sa.Float, nullable=False),
        sa.Column("tp1", sa.Float, nullable=False),
        sa.Column("tp2", sa.Float, nullable=False),
        sa.Column("tp2_basis", sa.String(12), nullable=False),
        sa.Column("r", sa.Float, nullable=False),
        sa.Column("qty", sa.Integer, nullable=False),
        sa.Column("risk_amount", sa.Float, nullable=False),
        sa.Column("risk_pct", sa.Float, nullable=False),
        sa.Column("conviction", sa.String(6), nullable=False),
        sa.Column("evidence_grade", sa.String(1)),
        sa.Column("s", sa.Float, nullable=False),
        sa.Column("t", sa.Float, nullable=False),
        sa.Column("score", sa.Float, nullable=False),
        sa.Column("late", sa.Boolean, nullable=False),
        sa.Column("bias_label", sa.String(10)),
        sa.Column("regime", sa.String(10)),
        sa.Column("reaction_state", sa.String(14)),
        sa.Column("why", sa.Text, nullable=False),
        sa.Column("why_source", sa.String(10), nullable=False),  # template / llm
        sa.Column("cluster_id", sa.BigInteger),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("force_exit_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("seen_at", sa.DateTime(timezone=True)),
        sa.Column("status_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('new', 'triggered', 'tp1', 'tp2', 'sl', 'expired', 'force_exit', 'skipped')",
            name="ck_trade_card_status",
        ),
        sa.CheckConstraint("conviction IN ('High', 'Medium', 'Low')", name="ck_trade_card_conviction"),
    )
    op.create_index("ix_trade_card_day", "trade_card", ["trading_day"])


def downgrade() -> None:
    op.drop_index("ix_trade_card_day", table_name="trade_card")
    op.drop_table("trade_card")
    op.drop_index("ix_candidate_run", table_name="candidate")
    op.drop_index("ix_candidate_day_symbol", table_name="candidate")
    op.drop_table("candidate")
    op.drop_index("ix_pipeline_run_day_ts", table_name="pipeline_run")
    op.drop_table("pipeline_run")
