"""Delivery (milestone 7), pure: journal matching, alerts, Telegram text and sending, the "Why" fallback."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta

import httpx
import pytest

from app.db.models import BrokerTrade, TradeCard
from app.delivery import alerts
from app.delivery.deliver import Notifier, card_facts, explain
from app.delivery.journal import journal_values, match_trades, parse_trades
from app.delivery.telegram import Telegram, card_text, status_text, target_parts
from app.llm.client import LlmResult
from tests.test_reaction import IST

T0 = datetime(2026, 12, 14, 10, 30, 2, tzinfo=IST)


def card(**kw) -> TradeCard:
    base = dict(
        id=7, candidate_id=1, trading_day=T0.date(), symbol="ABC", direction=1, setup="pullback",
        entry_low=99.0, entry_high=100.0, sl=98.0, targets=[104.0, 105.0, 106.0], targets_basis="PDH at 3.2R",
        targets_hit=0, r=2.0, qty=250,
        risk_amount=500.0, risk_pct=0.75, conviction="Medium", evidence_grade="A", s=0.49, t=0.31,
        score=0.42, late=False, bias_label="bullish", regime="trending", reaction_state="confirming",
        why="ABC wins order; price above VWAP (S +0.49, T +0.31).", why_source="template", cluster_id=None,
        status="new", approved_at=T0, valid_until=T0 + timedelta(minutes=45),
        force_exit_at=T0.replace(hour=15, minute=15, second=0), theoretical_r=None,
    )  # fmt: skip
    return TradeCard(**(base | kw))


def fill(tid: str, side: str, qty: int, px: float, at: datetime, **kw) -> BrokerTrade:
    return BrokerTrade(broker="kite", trade_id=tid, order_id="o" + tid, trading_day=at.date(), symbol="ABC",
                       side=side, qty=qty, price=px, product="MIS", fill_ts=at, card_id=kw.get("card_id"),
                       match=kw.get("match", "none"), fetched_at=at)  # fmt: skip


def test_parse_kite_trades_keeps_nse_cash_in_ist():
    rows = [
        {"trade_id": "1", "order_id": "9", "exchange": "NSE", "tradingsymbol": "ABC", "product": "MIS",
         "average_price": 99.9, "quantity": 250, "fill_timestamp": "2026-12-14 10:31:20",
         "order_timestamp": "2026-12-14 10:31:19", "transaction_type": "BUY"},
        {"trade_id": "2", "exchange": "NFO", "tradingsymbol": "ABC26DECFUT", "average_price": 1,
         "quantity": 1, "fill_timestamp": "2026-12-14 10:31:20", "transaction_type": "BUY"},
    ]  # fmt: skip
    out = parse_trades(rows, T0)
    assert len(out) == 1 and out[0]["side"] == "BUY" and out[0]["qty"] == 250
    assert out[0]["fill_ts"] == datetime(2026, 12, 14, 10, 31, 20, tzinfo=IST)


def test_match_entry_in_window_then_exit_and_ignore_others():
    c = card()
    trades = [
        fill("a", "BUY", 250, 99.9, T0 + timedelta(minutes=1)),
        fill("b", "SELL", 250, 101.9, T0 + timedelta(minutes=20)),
        fill("c", "BUY", 10, 99.0, T0 - timedelta(minutes=5)),  # before the card
        fill("d", "BUY", 10, 99.0, T0 + timedelta(minutes=200)),  # after the window
    ]
    assert match_trades(trades, [c], 90) == {"a": 7, "b": 7}
    # an exit with no matched entry stays unmatched
    assert match_trades([trades[1]], [c], 90) == {}


def test_journal_values_pnl_and_r():
    c = card(status="tp1")
    fills = [
        fill("a", "BUY", 150, 99.8, T0 + timedelta(minutes=1)),
        fill("b", "BUY", 100, 100.1, T0 + timedelta(minutes=2)),
        fill("c", "SELL", 250, 102.0, T0 + timedelta(minutes=30)),
    ]
    v = journal_values(c, fills)
    assert v["taken"] and v["entry_qty"] == 250 and v["entry_fill"] == pytest.approx(99.92)
    assert v["pnl"] == pytest.approx((102.0 - 99.92) * 250) and v["r_multiple"] == pytest.approx(1.04)
    assert v["exit_reason"] == "manual"  # card not closed yet when the trader got out
    open_only = journal_values(c, fills[:1])
    assert "pnl" not in open_only and open_only["exit_fill"] is None


def test_alert_problems_and_transitions():
    local = datetime(2026, 12, 14, 9, 5, tzinfo=IST)
    kw = dict(
        sources=[{"name": "nse_ann", "status": "stale", "last_error": "HTTP 503"},
                 {"name": "x", "status": "ok"}],
        feed={"status": "down", "detail": "socket closed"}, kite_logged_in=False,
        workers={"strategy": "down", "gatekeeper": "ok"}, local=local, trading_day=True,
        market_open=time(9, 15), market_close=time(15, 30), kite_check_at=time(9, 0),
    )  # fmt: skip
    bad = alerts.problems(**kw)
    # the feed only counts in market hours; Kite login from 09:00
    assert set(bad) == {"source:nse_ann", "broker:kite", "worker:strategy"}
    assert "HTTP 503" in bad["source:nse_ann"]
    assert alerts.problems(**(kw | {"trading_day": False, "sources": [], "workers": {}})) == {}
    assert "risk-off" in alerts.no_trade_day_text(["VIX +12%"]) and "VIX +12%" in alerts.no_trade_day_text(
        ["VIX +12%"]
    )


class FakeRedis:
    def __init__(self):
        self.kv: dict[str, str] = {}
        self.h: dict[str, dict] = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def delete(self, k):
        self.kv.pop(k, None)
        self.h.pop(k, None)

    async def hgetall(self, k):
        return dict(self.h.get(k, {}))

    def pipeline(self):
        r = self

        class P:
            ops: list = []

            def delete(self, k):
                self.ops.append(("d", k))

            def hset(self, k, mapping):
                self.ops.append(("h", k, mapping))

            async def execute(self):
                for op in self.ops:
                    if op[0] == "d":
                        r.h.pop(op[1], None)
                    else:
                        r.h[op[1]] = dict(op[2])
                self.ops = []

        return P()


async def test_transitions_once_then_recovered():
    r = FakeRedis()
    assert await alerts.transitions(r, {"feed:kite": "feed down"}) == ["⚠️ feed down"]
    assert await alerts.transitions(r, {"feed:kite": "feed down"}) == []
    assert await alerts.transitions(r, {}) == ["✅ recovered: feed down"]


async def test_telegram_send_and_notifier_once():
    sent: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/botTOKEN/sendMessage"
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True})

    tg = Telegram("TOKEN", "42", transport=httpx.MockTransport(handler))
    n = Notifier(tg, FakeRedis())  # type: ignore[arg-type]
    assert await n.once("card:7", card_text(card()))
    assert not await n.once("card:7", "again")  # once only
    assert len(sent) == 1 and sent[0]["chat_id"] == "42" and sent[0]["parse_mode"] == "HTML"
    text = sent[0]["text"]
    assert "<b>ABC · LONG</b>" in text and "Entry <b>99 – 100</b>" in text and "TP1 104 (2.0R)" in text
    assert "flat by 15:15" in text
    await tg.aclose()
    off = Notifier(Telegram("", ""), None)
    assert not off.enabled and not await off.once("x", "y")


async def test_telegram_failure_allows_retry():
    tg = Telegram("T", "1", transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))
    r = FakeRedis()
    n = Notifier(tg, r)  # type: ignore[arg-type]
    assert not await n.once("card:1", "x")
    assert "tg:card:1" not in r.kv  # not marked sent: the next pass tries again
    await tg.aclose()


def test_status_text():
    c = card(theoretical_r=1.5)
    assert status_text(c, "target", 106.0) == "<b>ABC LONG</b>: last target hit: fully booked at 106 · +1.50R"
    assert status_text(c, "tp1", 104.0) == "<b>ABC LONG</b>: TP1 hit: part booked, move SL to entry at 104"
    assert status_text(c, "tp2", 105.0).endswith("TP2 hit: part booked, move SL to TP1 at 105")
    assert status_text(c, "trail_stop", 104.0).endswith("previous target at 104 · +1.50R")
    assert "entry zone reached at 100" in status_text(c, "triggered", 100.0)
    assert status_text(c, "expired", 100.0).endswith("expired: entry not reached in time")


def test_target_parts_add_up_to_the_quantity():
    assert target_parts(250, 3) == [84, 83, 83]
    assert target_parts(300, 6) == [50] * 6
    assert target_parts(2, 3) == [1, 1, 0]
    assert sum(target_parts(1234, 5)) == 1234 and target_parts(10, 0) == []


def test_card_text_lists_the_ladder():
    text = card_text(card())
    assert "TP1 104 (2.0R) sell 84 · TP2 105 (2.5R) sell 83 · TP3 106 (3.0R) sell 83" in text
    assert "Ladder ends at PDH at 3.2R · SL trails up" in text
    assert "Value" not in text  # no pool
    pooled = card_text(card(capital_free=300_000.0))
    assert "Value ₹25,000 of ₹300,000 free" in pooled and "cut the qty to fit" in pooled
    assert "set by" not in text  # a card from before migration 0020
    assert "risk ₹500 (0.75%) · set by liquidity" in card_text(card(qty_capped_by="liquidity"))


class FakeLlm:
    def __init__(self, why: str | None, status: str = "ok", delay: float = 0):
        self.why, self.status, self.delay = why, status, delay

    async def run(self, task, payload, user_text, schema, model_cls):
        import asyncio

        await asyncio.sleep(self.delay)
        out = {"why": self.why} if self.why is not None else None
        return LlmResult(self.status, out, "m", "v1")


async def test_explain_grounded_rejected_and_timeout():
    facts = card_facts(card(), "ABC wins Rs 900 crore order", {"price": 101.0, "vwap": 100.0, "rvol": 2.4})
    assert facts["price_vs_vwap"] == "above" and facts["rvol"] == "2.4" and facts["S"] == "+0.49"
    good = "ABC won a Rs 900 crore order and trades above VWAP on 2.4x volume."
    assert await explain(FakeLlm(good), facts, 1) == (good, None)  # type: ignore[arg-type]
    bad = "ABC won a Rs 950 crore order."
    assert await explain(FakeLlm(bad), facts, 1) == (None, bad)  # type: ignore[arg-type]
    assert await explain(FakeLlm(good, delay=0.5), facts, 0.05) == (None, None)  # type: ignore[arg-type]
    assert await explain(FakeLlm(None, "off"), facts, 1) == (None, None)  # type: ignore[arg-type]
    assert await explain(None, facts, 1) == (None, None)


async def test_record_only_card_gets_one_do_not_enter_then_silence():
    from app.delivery.deliver import announce_changes
    from app.delivery.tracking import Change

    c = card(record_only="trade_limit")

    class Session:
        async def get(self, model, i):
            return c

    class Sessions:
        def __call__(self):
            return self

        async def __aenter__(self):
            return Session()

        async def __aexit__(self, *a):
            return False

    sent: list[tuple[str, str]] = []

    class Note:
        async def once(self, key, text, ttl_s=0):
            sent.append((key, text))
            return True

    changes = [Change(7, "ABC", "record_only", T0, 100.0, "the day's trades are already taken"),
               Change(7, "ABC", "triggered", T0, 100.0)]  # fmt: skip
    await announce_changes(Sessions(), changes, Note(), None)  # type: ignore[arg-type]
    text = ("<b>ABC LONG</b>: do not enter: the day's trades are already taken. "
            "Tracked for the record only (History, after the close).")  # fmt: skip
    assert sent == [("card:7:record_only", text)]
