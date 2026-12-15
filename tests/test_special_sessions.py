"""Special sessions (milestone 17, HLD §5.1.4): Muhurat trading marked, its times configured, the live feed
records it, no cards (not a trading day), and an alert while its times are missing."""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import delete

from app.core.config import CalendarConfig, SpecialSessionConfig
from app.db.models import TradingCalendar as CalendarRow
from app.db.repos import reference as ref_repo
from app.delivery import alerts
from app.ingest.calendar import SpecialSession, TradingCalendar, parse_holidays, with_special_sessions
from app.ingest.kite_stream import Tick
from app.ingest.market_data import MarketDataService, StreamInstrument
from tests.conftest import FETCHED_AT
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_market_data import FakeSink
from tests.test_reaction import IST

DIWALI = date(2026, 11, 8)  # Sunday in 2026
NSE = {"CM": [
    {"tradingDate": "26-Jan-2026", "description": "Republic Day"},
    {"tradingDate": "08-Nov-2026", "description": "Diwali Laxmi Pujan*"},
]}  # fmt: skip


def cal_cfg(*specials: SpecialSessionConfig) -> CalendarConfig:
    return CalendarConfig(url="https://example.invalid", special_sessions=list(specials))


def test_nse_asterisk_marks_a_special_session_and_config_adds_times():
    rows = parse_holidays(NSE, "CM", FETCHED_AT)
    kinds = {r["date"]: r["session_type"] for r in rows}
    assert kinds == {date(2026, 1, 26): "normal", DIWALI: "special"}
    budget = SpecialSessionConfig(date=date(2027, 2, 1), open="09:15", close="15:30", description="Budget")
    muhurat = SpecialSessionConfig(date=DIWALI, open="18:00", close="19:00", description="Muhurat trading")
    rows = with_special_sessions(rows, cal_cfg(muhurat, budget), FETCHED_AT)
    by = {r["date"]: r for r in rows}
    assert by[DIWALI]["is_holiday"] and by[DIWALI]["open_time"] == time(18, 0)
    assert by[DIWALI]["description"] == "Diwali Laxmi Pujan*"
    assert not by[date(2027, 2, 1)]["is_holiday"] and by[date(2027, 2, 1)]["source"] == "config"
    assert by[date(2026, 1, 26)]["open_time"] is None


def test_market_hours_and_alerts():
    cal = TradingCalendar()
    cal.load([date(2026, 1, 26), DIWALI], [SpecialSession(DIWALI, time(18, 0), time(19, 0), "Muhurat")])
    assert cal.market_hours(date(2026, 12, 14), time(9, 15), time(15, 30)) == (time(9, 15), time(15, 30))
    assert cal.market_hours(DIWALI, time(9, 15), time(15, 30)) == (time(18, 0), time(19, 0))
    assert not cal.is_trading_day(DIWALI)  # no pipeline runs, no cards
    assert cal.market_hours(date(2026, 1, 26), time(9, 15), time(15, 30)) is None
    assert [s.date for s in cal.upcoming_specials(date(2026, 11, 2), 7)] == [DIWALI]
    assert cal.upcoming_specials(date(2026, 10, 20), 7) == []
    assert alerts.special_session_problems(cal.upcoming_specials(date(2026, 11, 2), 7)) == {}
    untimed = [SpecialSession(DIWALI, None, None, "Diwali Laxmi Pujan*")]
    bad = alerts.special_session_problems(untimed)
    assert (
        list(bad) == ["calendar:special:2026-11-08"]
        and "calendar.special_sessions" in bad[f"calendar:special:{DIWALI}"]
    )


async def test_feed_builds_bars_in_the_special_session(cfg):
    sink = FakeSink()
    s = MarketDataService(
        [StreamInstrument("RELIANCE", 1, "EQ")], cfg, sink, hours=(time(18, 0), time(19, 0))
    )

    def at(h, m, sec=0):
        return datetime(2026, 11, 8, h, m, sec, tzinfo=IST)

    s.on_ticks([Tick(1, 1300.0, 1000, None, at(17, 59, 50))], at(17, 59, 50))  # baseline before the open
    t, vol = at(18, 0, 0), 1000
    while t < at(18, 3, 30):  # a tick every 10 s
        vol += 10
        s.on_ticks([Tick(1, 1300.0 + t.minute, vol, None, t)], t)
        await s.on_clock(t)
        t = datetime.fromtimestamp(t.timestamp() + 10, IST)
    assert s.builder.in_session(at(18, 30)) and not s.builder.in_session(at(10, 0))
    mins = sorted(b.ts for b in sink.bars if b.interval == "1m")
    assert mins[:3] == [at(18, 0), at(18, 1), at(18, 2)]


async def test_special_sessions_round_trip(sessions):  # noqa: F811
    day = date(2001, 11, 8)
    async with sessions.begin() as s:
        await s.execute(delete(CalendarRow).where(CalendarRow.date == day))
        await ref_repo.upsert_calendar(s, [{"date": day, "segment": "CM", "is_holiday": True,
                                            "session_type": "special", "open_time": time(18, 15),
                                            "close_time": time(19, 15), "description": "Muhurat",
                                            "source": "test", "fetched_at": FETCHED_AT}])  # fmt: skip
    try:
        cal = TradingCalendar()
        async with sessions() as s:
            await ref_repo.load_calendar(s, cal, "CM")
        assert cal.special(day) == SpecialSession(day, time(18, 15), time(19, 15), "Muhurat")
        assert not cal.is_trading_day(day)
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(CalendarRow).where(CalendarRow.date == day))


def test_past_holidays_from_config(cfg):
    from app.ingest.calendar import past_holiday_rows

    past = cfg.calendar.past_holidays
    days = [h.date for h in past]
    assert len(days) == len(set(days)) and all(d.weekday() < 5 for d in days)  # weekdays, no duplicates
    assert {d.year for d in days} == {2023, 2024, 2025}
    rows = past_holiday_rows(cfg.calendar, FETCHED_AT)
    by_day = {r["date"]: r for r in rows}
    assert by_day[date(2023, 6, 29)]["description"] == "Bakri Id"  # moved from the 28th by NSE
    muhurat = by_day[date(2024, 11, 1)]
    assert muhurat["is_holiday"] and muhurat["session_type"] == "special" and muhurat["source"] == "config"
    assert muhurat["description"].endswith("*") and muhurat["open_time"] is None
    cal = TradingCalendar()
    cal.load(days)
    assert not cal.is_trading_day(date(2024, 11, 1)) and not cal.is_trading_day(date(2025, 3, 14))
    assert cal.is_trading_day(date(2024, 11, 4))  # the Monday after Diwali traded
