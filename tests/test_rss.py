from app.ingest.rss import parse_feed
from tests.conftest import FETCHED_AT


def parse(cfg, fixture_bytes, source, fixture):
    return parse_feed(
        fixture_bytes(fixture),
        source=source,
        cfg=cfg.sources[source],
        fetched_at=FETCHED_AT,
        future_tolerance_s=120,
    )


def test_et_markets(cfg, fixture_bytes):
    items = parse(cfg, fixture_bytes, "et_markets", "et_markets.xml")
    assert len(items) > 10
    assert all(i.ts_quality == "feed" for i in items)
    assert all(i.headline and i.source_uid and i.publisher == "ET Markets" for i in items)
    assert len({i.source_uid for i in items}) == len(items)
    assert all(i.published_at.tzinfo is not None for i in items)


def test_nse_rss_headline_and_uid(cfg, fixture_bytes):
    items = parse(cfg, fixture_bytes, "nse_filings_rss", "nse_rss.xml")
    assert len(items) > 50
    first = items[0]
    assert first.headline.startswith("Max Estates Limited: ")
    assert "SUBJECT" not in first.headline
    assert first.source_uid == first.url  # NSE RSS has no guid; the attachment link is unique
    assert first.source_type == "filing"
    assert first.ts_quality == "inferred"  # NSE RSS dates carry no zone


def test_sebi_dates_only(cfg, fixture_bytes):
    items = parse(cfg, fixture_bytes, "sebi", "sebi.xml")
    assert items and all(i.ts_quality == "inferred" for i in items)


def test_rbi_html_body_is_cleaned(cfg, fixture_bytes):
    items = parse(cfg, fixture_bytes, "rbi_press", "rbi_press.xml")
    assert items
    assert all("<" not in (i.body or "") for i in items)
    assert all(i.raw.get("title") for i in items)
