"""Milestone 4: gatekeeper — event clusters with append-only versions, dedup columns on news_item.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("news_item", sa.Column("url_hash", sa.String(64)))
    op.add_column("news_item", sa.Column("dedup_kind", sa.String(12)))
    op.add_column("news_item", sa.Column("link", JSONB))
    op.create_index("ix_news_item_url_hash", "news_item", ["url_hash"])
    op.create_index("ix_news_item_cluster_id", "news_item", ["cluster_id"])
    # The gatekeeper's work queue: items not processed yet, oldest first.
    op.create_index(
        "ix_news_item_unprocessed", "news_item", ["id"], postgresql_where=sa.text("processed_at IS NULL")
    )
    op.create_check_constraint(
        "ck_news_item_dedup_kind",
        "news_item",
        "dedup_kind IS NULL OR dedup_kind IN ('new', 'semantic', 'near', 'exact', 'dropped')",
    )

    op.create_table(
        "event_cluster",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("scope", sa.String(8), nullable=False),
        sa.Column("symbols", ARRAY(sa.String(32)), nullable=False),
        sa.Column("first_seen", TSZ, nullable=False),
        sa.Column("first_available_at", TSZ, nullable=False),
        sa.Column("last_item_at", TSZ, nullable=False),
        sa.Column("latest_version", sa.Integer, nullable=False),
        sa.Column("has_primary", sa.Boolean, nullable=False),
        sa.Column("held", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.CheckConstraint("scope IN ('stock', 'macro')", name="ck_event_cluster_scope"),
    )
    op.create_index("ix_event_cluster_symbols", "event_cluster", ["symbols"], postgresql_using="gin")
    op.create_index("ix_event_cluster_last_item_at", "event_cluster", ["last_item_at"])

    op.create_table(
        "event_cluster_version",
        sa.Column(
            "cluster_id",
            sa.BigInteger,
            sa.ForeignKey("event_cluster.id", ondelete="CASCADE"),
            primary_key=True,
        ),  # fmt: skip
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("available_at", TSZ, nullable=False),
        sa.Column("headline", sa.Text, nullable=False),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("event_type_origin", sa.String(8), nullable=False),
        sa.Column("direction", sa.Integer),
        sa.Column("materiality", sa.Float, nullable=False),
        sa.Column("novelty", sa.Float),
        sa.Column("credibility_max", sa.Float, nullable=False),
        sa.Column("source_tier", sa.String(12), nullable=False),
        sa.Column("source_count", sa.Integer, nullable=False),
        sa.Column("item_count", sa.Integer, nullable=False),
        sa.Column("item_ids", ARRAY(sa.BigInteger), nullable=False),
        sa.Column("facts", JSONB),
        sa.Column("facts_dropped", sa.Integer, nullable=False, server_default="0"),
        sa.Column("model_agreement", sa.Boolean),
        sa.Column("evidence", JSONB, nullable=False),
        sa.Column("evidence_grade", sa.String(1)),
        sa.Column("pre_cutoff", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("trigger_item_id", sa.BigInteger, nullable=False),
        sa.Column("created_at", TSZ, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("direction IS NULL OR direction IN (-1, 0, 1)", name="ck_ecv_direction"),
        sa.CheckConstraint(
            "evidence_grade IS NULL OR evidence_grade IN ('A', 'B', 'C')", name="ck_ecv_grade"
        ),
    )
    op.create_index("ix_event_cluster_version_available_at", "event_cluster_version", ["available_at"])


def downgrade() -> None:
    op.drop_index("ix_event_cluster_version_available_at", table_name="event_cluster_version")
    op.drop_table("event_cluster_version")
    op.drop_index("ix_event_cluster_last_item_at", table_name="event_cluster")
    op.drop_index("ix_event_cluster_symbols", table_name="event_cluster")
    op.drop_table("event_cluster")
    op.drop_constraint("ck_news_item_dedup_kind", "news_item")
    op.drop_index("ix_news_item_unprocessed", table_name="news_item")
    op.drop_index("ix_news_item_cluster_id", table_name="news_item")
    op.drop_index("ix_news_item_url_hash", table_name="news_item")
    op.drop_column("news_item", "link")
    op.drop_column("news_item", "dedup_kind")
    op.drop_column("news_item", "url_hash")
