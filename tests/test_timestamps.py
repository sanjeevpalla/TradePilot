from datetime import UTC, datetime, timedelta

import pytest

from app.ingest.timestamps import resolve_published
from tests.conftest import FETCHED_AT


def r(value, tz="Asia/Kolkata", exact=False):
    return resolve_published(value, fetched_at=FETCHED_AT, tz_default=tz, future_tolerance_s=120, exact=exact)


def test_rfc822_with_zone_is_feed():
    assert r("Sat, 12 Dec 2026 17:43:14 +0530") == (datetime(2026, 12, 12, 12, 13, 14, tzinfo=UTC), "feed")


def test_rfc822_without_zone_assumes_default_and_is_inferred():
    # RBI feed style
    assert r("Thu, 10 Dec 2026 18:00:00") == (datetime(2026, 12, 10, 12, 30, tzinfo=UTC), "inferred")


def test_exchange_time_is_exact():
    assert r("12-Dec-2026 19:27:40", exact=True) == (
        datetime(2026, 12, 12, 13, 57, 40, tzinfo=UTC),
        "exchange_exact",
    )


def test_nse_rss_time_without_zone_is_inferred():
    assert r("12-Dec-2026 19:33:36")[1] == "inferred"


def test_date_only_is_inferred_midnight():
    # SEBI feed style: date and offset, no time
    assert r("11 Dec, 2026 +0530") == (datetime(2026, 12, 10, 18, 30, tzinfo=UTC), "inferred")


@pytest.mark.parametrize("value", [None, "", "not a date"])
def test_missing_or_garbage_falls_back_to_fetched_at(value):
    assert r(value) == (FETCHED_AT, "inferred")


def test_future_timestamp_falls_back_to_fetched_at():
    future = (FETCHED_AT + timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    assert r(future) == (FETCHED_AT, "inferred")


def test_small_clock_skew_is_tolerated():
    near = (FETCHED_AT + timedelta(seconds=60)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    assert r(near) == (FETCHED_AT + timedelta(seconds=60), "feed")
