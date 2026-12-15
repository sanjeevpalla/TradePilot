"""Pre-market watchlist (HLD §7.1): at 09:05 the stocks with the strongest overnight sentiment, top
``watchlist_size`` by |S|, stored with the bias in force and sent to Telegram.

Informational only: every run still scores the whole universe. Built point in time as of 09:05 on the day,
so a worker that starts late builds the same list (and does not send it after the close).
"""

from __future__ import annotations

import html
import logging
from dataclasses import asdict, dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import MarketBias
from app.db.repos import delivery as repo
from app.db.repos import intel as intel_repo
from app.db.repos import strategy as strategy_repo
from app.delivery.deliver import Notifier
from app.ingest.calendar import TradingCalendar
from app.research.service import sentiment_as_of

log = logging.getLogger("app.delivery")

BIAS = {"bullish": "Bullish", "bearish": "Bearish", "neutral": "Neutral", "risk_off": "Risk-off"}


@dataclass
class WatchItem:
    symbol: str
    s: float
    side: str  # long / short: the direction the news points
    headline: str | None
    event_type: str | None
    evidence_grade: str | None
    cluster_id: int | None
    news_count: int  # clusters contributing to S
    results_today: bool


def as_of(cfg: AppConfig, day: date) -> datetime:
    return datetime.combine(day, cfg.delivery.watchlist_at, ZoneInfo(cfg.timezone))


async def compute(
    session: AsyncSession, cfg: AppConfig, calendar: TradingCalendar, day: date, t: datetime
) -> tuple[list[WatchItem], MarketBias | None]:
    sent = await sentiment_as_of(session, cfg, calendar, t)
    floor = max(cfg.delivery.watchlist_min_s, 0.005)
    top = sorted((x for x in sent.values() if abs(x.s) >= floor), key=lambda x: (-abs(x.s), x.symbol))
    top = top[: cfg.delivery.watchlist_size]
    results = await strategy_repo.results_today(session, [x.symbol for x in top], day, t) if top else set()
    items = []
    for x in top:
        c = x.strongest
        items.append(
            WatchItem(
                symbol=x.symbol,
                s=round(x.s, 4),
                side="long" if x.s > 0 else "short",
                headline=c.headline if c else None,
                event_type=c.event_type if c else None,
                evidence_grade=c.evidence_grade if c else None,
                cluster_id=c.cluster_id if c else None,
                news_count=len({k.cluster_id for k in x.contributions}),
                results_today=x.symbol in results,
            )
        )
    return items, await intel_repo.bias_as_of(session, day, t)


def watchlist_text(day: date, items: list[WatchItem], bias: MarketBias | None, dashboard_url: str) -> str:
    if bias is None:
        head = "bias not computed"
    else:
        head = f"bias <b>{BIAS.get(bias.label, bias.label)}</b> (B {bias.score:+.2f})"
    lines = [f"📋 <b>Watchlist</b> {day:%a %d %b} · {head}"]
    if bias is not None and bias.label == "risk_off":
        lines.append("🛑 Risk-off: a No-Trade Day if it holds at the open.")
    if not items:
        lines.append("No stock has overnight news sentiment.")
    for i, it in enumerate(items, 1):
        arrow = "▲" if it.side == "long" else "▼"
        tags = [f"S {it.s:+.2f}"]
        if it.evidence_grade:
            tags.append(it.evidence_grade)
        if it.results_today:
            tags.append("results today")
        lines.append(f"{i}. {arrow} <b>{html.escape(it.symbol)}</b> {' · '.join(tags)}")
        if it.headline:
            h = it.headline if len(it.headline) <= 90 else it.headline[:89] + "…"
            lines.append(f"    {html.escape(h)}")
    lines.append(f"Informational: every stock is still scanned all day. {html.escape(dashboard_url)}")
    return "\n".join(lines)


async def build_watchlist(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    calendar: TradingCalendar,
    notifier: Notifier,
    now: datetime,
) -> bool:
    """Build today's watchlist once it is due; True when the day is done (built now or earlier)."""
    tz = ZoneInfo(cfg.timezone)
    local = now.astimezone(tz)
    day = local.date()
    if not calendar.is_trading_day(day) or local.time() < cfg.delivery.watchlist_at:
        return False
    async with sessions() as s:
        if await repo.watchlist_for(s, day) is not None:
            return True
    t = as_of(cfg, day)
    async with sessions.begin() as s:
        items, bias = await compute(s, cfg, calendar, day, t)
        saved = await repo.save_watchlist(s, {
            "trading_day": day, "as_of": t, "built_at": now, "bias_label": bias.label if bias else None,
            "no_trade": bias is not None and bias.label == "risk_off", "items": [asdict(i) for i in items],
        })  # fmt: skip
    if saved:
        log.info("watchlist built", extra={"day": str(day), "stocks": len(items)})
        if local.time() < cfg.session.market_close:
            await notifier.once(
                f"watchlist:{day}", watchlist_text(day, items, bias, cfg.guard.dashboard_url), 86_400
            )
    return True


__all__ = ["WatchItem", "as_of", "build_watchlist", "compute", "watchlist_text"]
