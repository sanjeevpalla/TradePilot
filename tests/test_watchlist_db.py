"""Pre-market watchlist (HLD §7.1): top stocks by |S| at 09:05, stored once and sent once.

Sentiment is faked (its own tests cover S); the bias, results and storage use the local Postgres on a 2001
day that no recorded data touches.
"""

from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import delete

from app.db.models import Watchlist
from app.delivery import watchlist as wl
from app.ingest.calendar import TradingCalendar
from app.research.sentiment import Contribution, TickerSentiment
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2001, 3, 6)  # a Tuesday


def ticker(sym: str, s: float, headline: str = "news", grade: str | None = "B") -> TickerSentiment:
    c = Contribution(1, 1, headline, "order_win", 1 if s > 0 else -1, s, 1.0, 1.0, s, grade, 30.0)
    return TickerSentiment(sym, s, [c])


class FakeNotifier:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def once(self, key, text, ttl_s=0):
        if any(k == key for k, _ in self.sent):
            return False
        self.sent.append((key, text))
        return True


def test_watchlist_text():
    items = [
        wl.WatchItem("INFY", 0.62, "long", "Infosys wins a <large> order", "order_win", "A", 1, 2, True),
        wl.WatchItem("MARUTI", -0.4, "short", "x" * 120, "litigation", None, 2, 1, False),
    ]
    bias = SimpleNamespace(label="risk_off", score=-0.71)
    text = wl.watchlist_text(DAY, items, bias, "http://localhost:8080")
    lines = text.splitlines()
    assert lines[0] == "📋 <b>Watchlist</b> Tue 06 Mar · bias <b>Risk-off</b> (B -0.71)"
    assert "No-Trade Day" in lines[1]
    assert lines[2] == "1. ▲ <b>INFY</b> S +0.62 · A · results today"
    assert "&lt;large&gt;" in lines[3]
    assert lines[4] == "2. ▼ <b>MARUTI</b> S -0.40" and lines[5].endswith("…") and len(lines[5]) == 4 + 90
    empty = wl.watchlist_text(DAY, [], None, "u")
    assert "bias not computed" in empty and "No stock has overnight news sentiment." in empty


async def test_built_once_at_0905_point_in_time(sessions, cfg, monkeypatch):  # noqa: F811
    seen: list[datetime] = []

    async def fake_sentiment(session, cfg_, calendar, t, symbol=None):
        seen.append(t)
        return {x.symbol: x for x in (ticker("TCS", 0.3), ticker("INFY", -0.55), ticker("HDFC", 0.0),
                                      ticker("SBIN", 0.7, "SBI order"), ticker("ITC", 0.04))}  # fmt: skip

    monkeypatch.setattr(wl, "sentiment_as_of", fake_sentiment)
    cfg = cfg.model_copy(update={"delivery": cfg.delivery.model_copy(update={"watchlist_size": 2})})
    cal, note = TradingCalendar(), FakeNotifier()
    async with sessions.begin() as s:
        await s.execute(delete(Watchlist).where(Watchlist.trading_day == DAY))
    try:
        early = datetime.combine(DAY, time(9, 0), IST)
        assert not await wl.build_watchlist(sessions, cfg, cal, note, early)
        late = datetime.combine(DAY, time(11, 40), IST)  # worker restarted late: still as of 09:05
        assert await wl.build_watchlist(sessions, cfg, cal, note, late)
        assert seen == [datetime.combine(DAY, time(9, 5), IST)]
        async with sessions() as s:
            row = await s.get(Watchlist, DAY)
        assert [i["symbol"] for i in row.items] == ["SBIN", "INFY"]  # by |S|, below 0.05 dropped, top 2
        assert row.items[1]["side"] == "short" and row.items[0]["headline"] == "SBI order"
        assert row.bias_label is None and not row.no_trade and row.built_at == late
        assert [k for k, _ in note.sent] == [f"watchlist:{DAY}"] and "bias not computed" in note.sent[0][1]
        assert await wl.build_watchlist(sessions, cfg, cal, note, late)  # done: not rebuilt, not resent
        assert len(seen) == 1 and len(note.sent) == 1
        sunday = datetime.combine(date(2001, 3, 4), time(9, 30), IST)
        assert not await wl.build_watchlist(sessions, cfg, cal, note, sunday)
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(Watchlist).where(Watchlist.trading_day == DAY))
