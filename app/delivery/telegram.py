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
    "tp1": "TP1 hit: move SL to entry",
    "tp2": "TP2 hit: target reached",
    "sl": "stop-loss hit",
    "break_even": "back to entry after TP1: out at break-even",
    "expired": "expired: entry not reached in time",
    "force_exit": "15:15 forced exit",
}


def _n(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def card_text(c: TradeCard) -> str:
    side = "LONG" if c.direction > 0 else "SHORT"
    setup = "Breakout" if c.setup == "breakout" else "Pullback to EMA9 / VWAP"
    worst = c.entry_high if c.direction > 0 else c.entry_low
    tp2_r = abs(c.tp2 - worst) / c.r
    late = " · LATE" if c.late else ""
    return "\n".join([
        f"<b>{html.escape(c.symbol)} · {side}</b> · {html.escape(c.conviction)} conviction{late}",
        f"{setup} · grade {c.evidence_grade or '-'}",
        html.escape(c.why),
        f"Entry <b>{_n(c.entry_low)} – {_n(c.entry_high)}</b> · SL <b>{_n(c.sl)}</b>",
        f"TP1 {_n(c.tp1)} (1R) · TP2 {_n(c.tp2)} ({html.escape(c.tp2_basis)}, {tp2_r:.1f}R)",
        f"Qty {c.qty} · risk ₹{c.risk_amount:,.0f} ({c.risk_pct}%)",
        f"Valid until {c.valid_until.astimezone(IST):%H:%M} · flat by "
        f"{c.force_exit_at.astimezone(IST):%H:%M} IST",
        f"S {c.s:+.2f} · T {c.t:+.2f} · Score {c.score:+.2f} · bias {c.bias_label or '-'} · "
        f"regime {c.regime or '-'}",
    ])  # fmt: skip


def status_text(c: TradeCard, status: str, price: float | None) -> str:
    at = f" at {_n(price)}" if price is not None and status not in ("expired",) else ""
    closed = status in ("tp2", "sl", "break_even", "force_exit")
    r = f" · {c.theoretical_r:+.2f}R" if c.theoretical_r is not None and closed else ""
    side = "LONG" if c.direction > 0 else "SHORT"
    return f"<b>{html.escape(c.symbol)} {side}</b>: {STATUS_TEXT.get(status, status)}{at}{r}"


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
