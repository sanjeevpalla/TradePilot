"""Outage recovery: ingestor run log, source of option-chain rows, stable NSE deal ids.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12
"""

import hashlib
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TSZ = sa.DateTime(timezone=True)


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _deal_uid(r: dict, category: str) -> str:
    """Same as app.ingest.extra_sources.deal_uid (copied: migrations must not import app code)."""
    raw = str(r.get("date") or "").strip()
    day = raw
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            day = datetime.strptime(raw.title() if fmt == "%d-%b-%Y" else raw, fmt).date().isoformat()  # noqa: DTZ007
            break
        except ValueError:
            continue
    qty, price = _num(r.get("qty")), _num(r.get("watp"))
    parts = [
        day,
        (r.get("symbol") or "").strip().upper(),
        (r.get("clientName") or "").strip().upper(),
        (r.get("buySell") or "").strip().upper(),
        str(int(qty)) if qty is not None else "",
        f"{price:.2f}" if price is not None else "",
        category,
    ]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def upgrade() -> None:
    op.create_table(
        "ingest_run",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("started_at", TSZ, nullable=False),
        sa.Column("last_seen_at", TSZ, nullable=False),
        sa.Column("stopped_cleanly", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_ingest_run_started_at", "ingest_run", ["started_at"])
    op.add_column("oi_snapshot", sa.Column("source", sa.String(8), nullable=False, server_default="nse"))

    # NSE deals: ids now match between the day's snapshot and the history API.
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, raw FROM news_item WHERE source = 'nse_deals' AND raw ? 'deal_type'")
    ).all()
    for id_, raw in rows:
        uid = _deal_uid(raw, raw["deal_type"])
        taken = conn.execute(
            sa.text("SELECT 1 FROM news_item WHERE source = 'nse_deals' AND source_uid = :u AND id <> :i"),
            {"u": uid, "i": id_},
        ).first()
        if taken:
            conn.execute(sa.text("DELETE FROM news_item WHERE id = :i"), {"i": id_})
        else:
            conn.execute(sa.text("UPDATE news_item SET source_uid = :u WHERE id = :i"), {"u": uid, "i": id_})


def downgrade() -> None:
    op.drop_column("oi_snapshot", "source")
    op.drop_index("ix_ingest_run_started_at", table_name="ingest_run")
    op.drop_table("ingest_run")
