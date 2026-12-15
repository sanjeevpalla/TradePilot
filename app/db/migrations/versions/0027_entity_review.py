"""Entity review queue (HLD §5.1.4): LLM entity links to confirm and alias suggestions to approve.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "entity_review",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("item_id", sa.BigInteger),
        sa.Column("symbol", sa.String(32)),
        sa.Column("candidates", ARRAY(sa.String(32)), nullable=False, server_default="{}"),
        sa.Column("alias", sa.Text),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("add_alias", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_entity_review_status", "entity_review", ["status", "created_at"])
    op.create_index("ix_entity_review_item", "entity_review", ["item_id"], unique=True,
                    postgresql_where=sa.text("kind = 'link'"))  # fmt: skip
    op.create_index("ix_entity_review_alias", "entity_review", ["symbol", sa.text("lower(alias)")],
                    unique=True, postgresql_where=sa.text("kind = 'alias'"))  # fmt: skip


def downgrade() -> None:
    op.drop_table("entity_review")
