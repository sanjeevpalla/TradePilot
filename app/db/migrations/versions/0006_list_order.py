"""Dashboard lists sorted by publication time: news by published_at, events by first_seen.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX ix_news_item_published_id ON news_item (published_at DESC, id DESC)")
    op.execute("CREATE INDEX ix_event_cluster_first_seen_id ON event_cluster (first_seen DESC, id DESC)")


def downgrade() -> None:
    op.drop_index("ix_event_cluster_first_seen_id", table_name="event_cluster")
    op.drop_index("ix_news_item_published_id", table_name="news_item")
