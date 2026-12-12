from datetime import UTC, datetime, time

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.clock import SimClock, ensure_utc, polling_tier
from app.core.pit import as_of
from app.db.models import NewsItem

WINDOW = (time(8, 0), time(16, 0))


@pytest.mark.parametrize(
    ("utc", "trading", "tier"),
    [
        (datetime(2026, 12, 14, 2, 30, tzinfo=UTC), True, "session"),  # 08:00 IST
        (datetime(2026, 12, 14, 2, 29, tzinfo=UTC), True, "off_hours"),  # 07:59 IST
        (datetime(2026, 12, 14, 10, 29, tzinfo=UTC), True, "session"),  # 15:59 IST
        (datetime(2026, 12, 14, 10, 30, tzinfo=UTC), True, "off_hours"),  # 16:00 IST
        (datetime(2026, 12, 14, 5, 0, tzinfo=UTC), False, "holiday"),
    ],
)
def test_polling_tier(utc, trading, tier):
    assert polling_tier(utc, trading, WINDOW) == tier


def test_naive_datetimes_are_rejected():
    with pytest.raises(ValueError):
        ensure_utc(datetime(2026, 12, 12, 10, 0))  # noqa: DTZ001
    with pytest.raises(ValueError):
        SimClock(datetime(2026, 12, 12, 10, 0))  # noqa: DTZ001


def test_as_of_filters_on_available_at_and_hides_unprocessed():
    t = datetime(2026, 12, 12, 5, 0, tzinfo=UTC)
    sql = str(as_of(select(NewsItem.id), NewsItem.available_at, t).compile(dialect=postgresql.dialect()))
    assert "news_item.available_at IS NOT NULL" in sql
    assert "news_item.available_at <= " in sql
