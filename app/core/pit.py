"""Point-in-time read layer (HLD §5.1.6, decision 16).

Every pipeline read of time-stamped data filters ``available_at <= t``. Live runs pass the current
clock; replays pass the simulated clock. Read services must build their queries through ``as_of``
so a future item can never leak into a past decision.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, Select

from app.core.clock import ensure_utc


def as_of[S: Select](stmt: S, available_at: ColumnElement[datetime], t: datetime) -> S:
    """Restrict ``stmt`` to rows that were available at time ``t``.

    Rows whose ``available_at`` is NULL (recorded but not yet processed) are never visible.
    """
    return stmt.where(available_at.is_not(None), available_at <= ensure_utc(t))
