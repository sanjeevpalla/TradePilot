"""Telegram notifier (HLD §5.6): new cards, status changes, No-Trade Day and system alerts.

Off when ``TP_TELEGRAM_BOT_TOKEN`` or ``TP_TELEGRAM_CHAT_ID`` is empty; a failed send is logged and never
stops the pipeline (the card stays on the dashboard).
"""

from __future__ import annotations

import html
import logging
from zoneinfo import ZoneInfo

import httpx

from app.db.models import TradeCard

log = logging.getLogger("app.delivery")
IST = ZoneInfo("Asia/Kolkata")

STATUS_TEXT = {
    "triggered": "entry zone reached",
    "target": "last target hit: fully booked",
    "sl": "stop-loss hit",
    "break_even": "back to entry after TP1: rest out at break-even",
    "trail_stop": "trailing stop hit: rest out at the previous target",
    "expired": "expired: entry not reached in time",
    "missed": "missed: the entry zone was reached before you could act",
    "cancelled": "cancelled before the entry: no trade",
    "force_exit": "15:15 forced exit",
}
CLOSED = ("target", "sl", "break_even", "trail_stop", "force_exit")


def describe(status: str) -> str:
    if status.startswith("tp") and status[2:].isdigit():
        k = int(status[2:])
        to = "entry" if k == 1 else f"TP{k - 1}"
        return f"TP{k} hit: part booked, move SL to {to}"
    return STATUS_TEXT.get(status, status)


def _n(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def target_parts(qty: int, n: int) -> list[int]:
    """Whole shares to book at each of ``n`` targets: equal parts, the odd shares on the first targets."""
    if n <= 0:
        return []
    base, extra = divmod(qty, n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def _verb(c: TradeCard) -> str:
    return "sell" if c.direction > 0 else "buy"


def card_text(c: TradeCard) -> str:
    side = "LONG" if c.direction > 0 else "SHORT"
    setup = "Breakout" if c.setup == "breakout" else "Pullback to EMA9 / VWAP"
    worst = c.entry_high if c.direction > 0 else c.entry_low
    parts = target_parts(c.qty, len(c.targets))
    ladder = " · ".join(
        f"TP{i} {_n(x)} ({abs(x - worst) / c.r:.1f}R) {_verb(c)} {q}"
        for i, (x, q) in enumerate(zip(c.targets, parts, strict=True), 1)
    )
    late = " · LATE" if c.late else ""
    return "\n".join([
        f"<b>{html.escape(c.symbol)} · {side}</b> · {html.escape(c.conviction)} conviction{late}",
        f"{setup} · grade {c.evidence_grade or '-'}",
        html.escape(c.why),
        f"Entry <b>{_n(c.entry_low)} – {_n(c.entry_high)}</b> · SL <b>{_n(c.sl)}</b>",
        ladder,
        f"Ladder ends at {html.escape(c.targets_basis)} · SL trails up",
        f"Qty {c.qty} · risk ₹{c.risk_amount:,.0f} ({c.risk_pct}%)"
        + (f" · set by {CAPPED_BY[c.qty_capped_by]}" if c.qty_capped_by in CAPPED_BY else ""),
        *pool_lines(c),
        (f"Entry from {c.entry_from.astimezone(IST):%H:%M} · " if c.entry_from else "")
        + f"Valid until {c.valid_until.astimezone(IST):%H:%M} · flat by "
        f"{c.force_exit_at.astimezone(IST):%H:%M} IST",
        f"S {c.s:+.2f} · T {c.t:+.2f} · Score {c.score:+.2f} · bias {c.bias_label or '-'} · "
        f"regime {c.regime or '-'}",
    ])  # fmt: skip


CAPPED_BY = {  # the sizing limit that set a card's quantity (strategy.plan.position_size)
    "risk": "risk per trade",
    "margin": "MIS margin",
    "liquidity": "liquidity",
    "pool_share": "its share of the pool",
    "capital": "capital pool",
}


def pool_lines(c: TradeCard) -> list[str]:
    """Position value against the capital pool; a warning that it was sized before any other fill."""
    if c.capital_free is None:
        return []
    worst = c.entry_high if c.direction > 0 else c.entry_low
    return [
        f"Value ₹{c.qty * worst:,.0f} of ₹{c.capital_free:,.0f} free · sized on open trades when sent: "
        "if you fill another card first, cut the qty to fit"
    ]


def status_text(c: TradeCard, status: str, price: float | None) -> str:
    at = f" at {_n(price)}" if price is not None and status not in ("expired", "missed", "cancelled") else ""
    closed = status in CLOSED
    r = f" · {c.theoretical_r:+.2f}R" if c.theoretical_r is not None and closed else ""
    side = "LONG" if c.direction > 0 else "SHORT"
    return f"<b>{html.escape(c.symbol)} {side}</b>: {describe(status)}{at}{r}"


def record_only_text(c: TradeCard, note: str) -> str:
    """A card that was waiting is now past the day's limits: not a trade, tracked for the record only."""
    side = "LONG" if c.direction > 0 else "SHORT"
    why = f": {html.escape(note, quote=False)}" if note else ""
    return (
        f"<b>{html.escape(c.symbol)} {side}</b>: do not enter{why}. "
        "Tracked for the record only (History, after the close)."
    )


def moved_text(c: TradeCard) -> str:
    """A waiting card's levels moved with the trend (entry mode follow): the numbers to use now."""
    side = "LONG" if c.direction > 0 else "SHORT"
    tps = " · ".join(_n(x) for x in (c.targets or [])[:3]) + (" …" if len(c.targets or []) > 3 else "")
    return (
        f"<b>{html.escape(c.symbol)} {side}</b>: entry zone moved with the trend\n"
        f"Entry {_n(c.entry_low)} – {_n(c.entry_high)} · SL {_n(c.sl)} · TP {tps}"
    )


class Telegram:
    def __init__(self, token: str, chat_id: str, transport: httpx.AsyncBaseTransport | None = None):
        self.enabled = bool(token and chat_id)
        self._chat = chat_id
        self._client = httpx.AsyncClient(base_url=f"https://api.telegram.org/bot{token}", timeout=10,
                                         transport=transport)  # fmt: skip

    async def send(self, text: str) -> bool:
        if not self.enabled:
            return False
        try:
            body = {
                "chat_id": self._chat,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            r = await self._client.post("/sendMessage", json=body)
            if r.status_code != 200:
                log.warning("telegram send failed", extra={"status": r.status_code, "body": r.text[:200]})
                return False
            return True
        except httpx.HTTPError as e:
            log.warning("telegram send failed", extra={"error": type(e).__name__})
            return False

    async def aclose(self) -> None:
        await self._client.aclose()
