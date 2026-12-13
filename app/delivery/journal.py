"""Journal (HLD §5.6, Spec v2 §13): what was actually traded, read from Kite (read-only) and matched to cards.

Every minute in session the day's fills (``GET /trades``) are stored. A fill is matched to a card when the
symbol is the same and it lands in the card's window: an entry-side fill (BUY for a Long, SELL for a Short)
from the card's approval to ``match_window_min`` minutes after; an exit-side fill after a matched entry. The
journal row of each matched card is then rebuilt from its fills: average entry and exit, P&L and R on the
closed quantity. Fills that fit no card stay "unmatched" for the trader to link or mark as manual.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import IST
from app.db.models import BrokerTrade, TradeCard
from app.db.repos import delivery as repo
from app.db.repos import strategy as strategy_repo

log = logging.getLogger("app.delivery")

FINAL = repo.FINAL


def _ts(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=IST)
    return datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)


def parse_trades(rows: Sequence[dict], now: datetime) -> list[dict]:
    """Kite ``/trades`` rows (NSE cash only) as ``broker_trade`` values."""
    out = []
    for r in rows:
        if r.get("exchange") != "NSE":
            continue
        fill = _ts(r.get("fill_timestamp") or r.get("exchange_timestamp"))
        if fill is None:
            continue
        out.append(
            {
                "broker": "kite",
                "trade_id": str(r["trade_id"]),
                "order_id": str(r.get("order_id") or ""),
                "trading_day": fill.astimezone(IST).date(),
                "symbol": str(r["tradingsymbol"]),
                "side": str(r["transaction_type"]).upper()[:4],
                "qty": int(r.get("quantity") or r.get("filled_quantity") or 0),
                "price": float(r["average_price"]),
                "product": r.get("product"),
                "fill_ts": fill,
                "order_ts": _ts(r.get("order_timestamp")),
                "fetched_at": now,
            }
        )
    return out


def _entry_side(c: TradeCard) -> str:
    return "BUY" if c.direction > 0 else "SELL"


def match_trades(
    trades: Sequence[BrokerTrade], cards: Sequence[TradeCard], window_min: int
) -> dict[str, int]:
    """trade_id -> card_id for unmatched fills that fit a card (fills in time order)."""
    out: dict[str, int] = {}
    entered: dict[int, datetime] = {
        t.card_id: t.fill_ts for t in trades if t.card_id is not None and t.match != "none"
    }
    window = timedelta(minutes=window_min)
    for t in sorted(trades, key=lambda x: x.fill_ts):
        if t.match != "none":
            continue
        for c in cards:
            if c.symbol != t.symbol:
                continue
            if t.side == _entry_side(c) and c.approved_at <= t.fill_ts <= c.approved_at + window:
                out[t.trade_id] = c.id
                entered.setdefault(c.id, t.fill_ts)
                break
            if t.side != _entry_side(c) and c.id in entered and t.fill_ts >= entered[c.id]:
                out[t.trade_id] = c.id
                break
    return out


@dataclass(frozen=True)
class Fills:
    entry_ts: datetime | None
    entry: float | None
    entry_qty: int
    exit_ts: datetime | None
    exit: float | None
    exit_qty: int


def summarize(c: TradeCard, fills: Sequence[BrokerTrade]) -> Fills:
    ins = [f for f in fills if f.side == _entry_side(c)]
    outs = [f for f in fills if f.side != _entry_side(c)]

    def avg(xs):
        q = sum(x.qty for x in xs)
        return (sum(x.price * x.qty for x in xs) / q if q else None), q

    e, eq = avg(ins)
    x, xq = avg(outs)
    return Fills(
        min((f.fill_ts for f in ins), default=None),
        e,
        eq,
        max((f.fill_ts for f in outs), default=None),
        x,
        xq,
    )


def journal_values(c: TradeCard, fills: Sequence[BrokerTrade]) -> dict:
    f = summarize(c, fills)
    v: dict = {
        "taken": True if f.entry_qty else None,
        "entry_fill_ts": f.entry_ts,
        "entry_fill": round(f.entry, 4) if f.entry is not None else None,
        "entry_qty": f.entry_qty or None,
        "exit_fill_ts": f.exit_ts,
        "exit_fill": round(f.exit, 4) if f.exit is not None else None,
        "exit_qty": f.exit_qty or None,
        "source": "kite",
    }
    if f.entry is not None and f.exit is not None:
        closed = min(f.entry_qty, f.exit_qty)
        move = c.direction * (f.exit - f.entry)
        v["pnl"] = round(move * closed, 2)
        v["r_multiple"] = round(move / c.r, 3) if c.r else None
        v["exit_reason"] = c.status if c.status in FINAL else "manual"
    return v


async def sync_journal(
    sessions: async_sessionmaker[AsyncSession], rows: Sequence[dict], day, now: datetime, window_min: int
) -> dict[str, int]:
    """Store fills, match them, rebuild the journal of each matched card. Returns counts."""
    parsed = [r for r in parse_trades(rows, now) if r["trading_day"] == day]
    async with sessions.begin() as s:
        stored = await repo.upsert_trades(s, parsed)
        trades = await repo.trades(s, day)
        cards = await strategy_repo.cards_as_of(s, day, now)
        matches = match_trades(trades, cards, window_min)
        for tid, cid in matches.items():
            await repo.link_trade(s, "kite", tid, cid, "auto")
        await rebuild_journal(s, [c for c in cards if any(t.card_id == c.id for t in trades)
                                  or c.id in matches.values()], now)  # fmt: skip
    return {"fills": len(parsed), "new": stored, "matched": len(matches)}


async def rebuild_journal(
    s: AsyncSession, cards: Sequence[TradeCard], now: datetime, *, clear_empty: bool = False
) -> None:
    """Rebuild each card's fill fields from its fills; ``clear_empty`` blanks them when none are left."""
    if not cards:
        return
    by_card: dict[int, list[BrokerTrade]] = {}
    for t in await repo.trades_for(s, [c.id for c in cards]):
        by_card.setdefault(t.card_id or 0, []).append(t)
    for c in cards:
        fills = by_card.get(c.id, [])
        if fills:
            await repo.upsert_journal(s, c.id, now, **journal_values(c, fills))
        elif clear_empty:
            await repo.upsert_journal(s, c.id, now, **dict.fromkeys(EMPTY))


EMPTY = ("entry_fill_ts", "entry_fill", "entry_qty", "exit_fill_ts", "exit_fill", "exit_qty", "exit_reason",
         "pnl", "r_multiple")  # fmt: skip


__all__ = ["journal_values", "match_trades", "parse_trades", "rebuild_journal", "summarize", "sync_journal"]
