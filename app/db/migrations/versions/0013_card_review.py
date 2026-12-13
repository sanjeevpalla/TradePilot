"""Card reviews (HLD §10.3): root cause of every closed card, drafted, then confirmed by the trader.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "card_review",
        sa.Column(
            "card_id", sa.BigInteger, sa.ForeignKey("trade_card.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("kind", sa.String(4), nullable=False),
        sa.Column("outcome", sa.String(12), nullable=False),
        sa.Column("theoretical_r", sa.Float, nullable=False),
        sa.Column("facts", JSONB, nullable=False),
        sa.Column("suggested", sa.String(20), nullable=False),
        sa.Column("llm_cause", sa.String(20)),
        sa.Column("llm_reason", sa.Text),
        sa.Column("llm_status", sa.String(12), nullable=False),
        sa.Column("cause", sa.String(20)),
        sa.Column("notes", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("kind IN ('loss', 'win')", name="ck_card_review_kind"),
    )
    op.create_index("ix_card_review_pending", "card_review", ["reviewed_at"])


def downgrade() -> None:
    op.drop_table("card_review")
