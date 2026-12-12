"""published_at and ts_quality rules (HLD §5.1.6, §11 "Item without a usable timestamp").

- Full timestamp with a time zone from the feed            -> feed
- Exchange dissemination time (caller passes exact=True)   -> exchange_exact
- Time present but no zone (zone assumed from config)      -> inferred
- Date only (time unknown; midnight in the assumed zone)   -> inferred
- Missing, unparseable, or in the future                   -> published_at = fetched_at, inferred
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from app.ingest.types import TsQuality

_WITH_TIME_NAIVE = ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S")
_DATE_ONLY = ("%d %b, %Y %z", "%d %b %Y %z", "%d-%b-%Y", "%Y-%m-%d", "%d %b, %Y", "%d %b %Y")
_RFC_HAS_TIME = re.compile(r"\d{1,2}:\d{2}")


def _parse(value: str, tz: ZoneInfo) -> tuple[datetime, bool, bool] | None:
    """Return (datetime aware, had_zone, had_time) or None."""
    v = value.strip()
    if not v:
        return None
    if _RFC_HAS_TIME.search(v):
        try:
            dt = parsedate_to_datetime(v)
        except (TypeError, ValueError, IndexError):
            dt = None
        if dt is not None:
            return (dt, True, True) if dt.tzinfo else (dt.replace(tzinfo=tz), False, True)
        try:
            dt = datetime.fromisoformat(v)
            return (dt, True, True) if dt.tzinfo else (dt.replace(tzinfo=tz), False, True)
        except ValueError:
            pass
        for fmt in _WITH_TIME_NAIVE:
            try:
                return datetime.strptime(v, fmt).replace(tzinfo=tz), False, True  # noqa: DTZ007
            except ValueError:
                continue
        return None
    for fmt in _DATE_ONLY:
        try:
            dt = datetime.strptime(v, fmt)  # noqa: DTZ007
        except ValueError:
            continue
        if dt.tzinfo is None:
            return dt.replace(tzinfo=tz), False, False
        # date with an offset but no time: midnight in the stated zone
        return dt, True, False
    return None


def resolve_published(
    value: str | None,
    *,
    fetched_at: datetime,
    tz_default: str | None,
    future_tolerance_s: int,
    exact: bool = False,
) -> tuple[datetime, TsQuality]:
    tz = ZoneInfo(tz_default or "UTC")
    parsed = _parse(value, tz) if value else None
    if parsed is None:
        return fetched_at, "inferred"
    dt, had_zone, had_time = parsed
    dt = dt.astimezone(UTC)
    if dt > fetched_at + timedelta(seconds=future_tolerance_s):
        return fetched_at, "inferred"
    if not had_time:
        return dt, "inferred"
    if exact:
        return dt, "exchange_exact"
    return dt, ("feed" if had_zone else "inferred")
