"""End-of-day card debrief (History page): why a card was issued, what it planned, what happened, what
the rest of the day did, what the other entry modes would have done, and a few rule-based takeaways.

Built from recorded data only (the card, its candidate, its lifecycle, the journal, the 1-minute candles and
the shadow pricing), so every number is exact; no LLM. Available once the market has closed for the card's
day and the card is final. ``build`` is pure; ``card_debrief`` gathers its inputs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import IST
from app.core.config import AppConfig
from app.db.models import Candidate, CardReview, Journal, TradeCard
from app.db.repos import delivery as repo
from app.db.repos import learning as learning_repo
from app.delivery.tracker import FINAL, NO_ENTRY, Levels
from app.delivery.tracking import base_levels, card_levels
from app.learning.reviews import CAUSES
from app.quant.service import TrendPoint, trend_as_of

CANCEL_WHY = {
    "trend_guard": "the trend guard cancelled it while it waited",
    "trade_limit": "the day's trades were already taken",
    "capital": "no capital was left in the pool when it would have filled",
}
STATUS_WORDS = {
    "target": "every target hit", "sl": "stopped out", "break_even": "out at break-even after TP1",
    "trail_stop": "out on the trailing stop after TP2 or later", "force_exit": "closed at the forced exit",
    "expired": "expired without an entry", "missed": "missed: the zone was reached before you could act",
    "cancelled": "cancelled before the entry",
}  # fmt: skip
SETUP_WORDS = {"pullback": "a pullback to EMA9 / VWAP", "breakout": "an opening-range breakout"}


class Bar(Protocol):
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float


@dataclass
class Debrief:
    available: bool
    note: str = ""  # why it is not available yet
    headline: str = ""
    sections: list[dict[str, Any]] = field(default_factory=list)  # {"title": str, "items": [str]}
    takeaways: list[str] = field(default_factory=list)


def _t(ts: datetime | None) -> str:
    return ts.astimezone(IST).strftime("%H:%M") if ts else "–"


def _p(x: float | None) -> str:
    return "–" if x is None else f"{x:,.2f}"


def _r(x: float | None) -> str:
    return "–" if x is None else f"{x:+.2f}R"


def _inr(x: float) -> str:
    return f"{'−' if x < 0 else ''}₹{abs(x):,.{0 if abs(x) >= 100 else 2}f}"


RECORD_WHY = {
    "trade_limit": "the day's trades were already taken",
    "card_limit": "the day's cards were already issued",
    "capital": "no capital was free in the pool",
}
CAPPED = {
    "risk": "risk", "margin": "MIS margin", "liquidity": "liquidity", "pool_share": "its share of the pool",
    "capital": "the capital pool",
}  # fmt: skip


def _event(status: str) -> str:
    if status == "triggered":
        return "entered"
    if status.startswith("tp") and status[2:].isdigit():
        return f"TP{status[2:]} hit"
    return STATUS_WORDS.get(status, status)


def _gap(b: Bar, lo: float, hi: float) -> float:
    """How far a candle stayed from the zone [lo, hi] (0 when it touched it)."""
    return lo - b.h if b.h < lo else b.l - hi if b.l > hi else 0.0


def day_after(lv: Levels, bars: Sequence[Bar], start: datetime, close: datetime) -> dict[str, Any] | None:
    """The price from ``start`` to the close, against the card's levels: high, low, last close, the best and
    worst moves from the worst fill in R, whether TP1 traded, and the nearest approach to the zone while
    the card could fill."""
    day = [b for b in bars if start <= b.ts < close]
    if not day or lv.r <= 0:
        return None
    d, worst = lv.direction, lv.entry
    hi, lo = max(b.h for b in day), min(b.l for b in day)
    best = ((hi - worst) if d > 0 else (worst - lo)) / lv.r
    adverse = max(0.0, ((worst - lo) if d > 0 else (hi - worst)) / lv.r)
    tp1 = lv.targets[0] if lv.targets else None
    tp1_at = next((b.ts for b in day if tp1 is not None and (b.h >= tp1 if d > 0 else b.l <= tp1)), None)
    end = min(lv.valid_until, lv.force_exit_at)
    window = [b for b in day if b.ts < end]
    nearest = min((_gap(b, lv.entry_low, lv.entry_high) for b in window), default=None)
    return {"high": hi, "low": lo, "close": day[-1].c, "best_r": best, "adverse_r": adverse,
            "tp1_at": tp1_at, "nearest": nearest, "last_ts": day[-1].ts}  # fmt: skip


def build(
    c: TradeCard,
    cand: Candidate | None,
    events: Sequence[tuple[datetime, str, float | None]],
    journal: Journal | None,
    review: CardReview | None,
    bars: Sequence[Bar],
    close: datetime,
    live_variant: str,
    guard_point: TrendPoint | None = None,
) -> Debrief:
    lv, planned = card_levels(c), base_levels(c, cand)
    long = c.direction > 0
    side = "Long" if long else "Short"
    tech = cand.technicals if cand is not None and isinstance(cand.technicals, dict) else {}
    entered = c.triggered_at is not None
    status = STATUS_WORDS.get(c.status, c.status)
    out = Debrief(available=True)
    cancel = CANCEL_WHY.get(c.cancel_reason or "") if c.status == "cancelled" else None
    record = RECORD_WHY.get(c.record_only or "", "past the day's limits") if c.record_only else None
    out.headline = (
        f"{c.symbol} {side}"
        + (" (record only)" if record else "")
        + f": {status}"
        + (f" ({cancel})" if cancel else "")
        + (f" · {_r(c.theoretical_r)}" if entered and c.theoretical_r is not None else "")
    )

    # 1. why it was issued
    why = [c.why]
    why.append(
        f"News score S {c.s:+.2f} and chart score T {c.t:+.2f} (score {c.score:+.2f}): "
        f"{c.conviction} conviction, "
        f"evidence grade {c.evidence_grade or 'n/a'}."
    )
    ctx = [f"market bias {c.bias_label or 'n/a'}", f"regime {c.regime or 'n/a'}"]
    if c.reaction_state:
        ctx.append(f"reaction {c.reaction_state.replace('_', ' ')}")
    rvol = tech.get("rvol")
    if rvol:
        ctx.append(f"relative volume {float(rvol):.1f}")
    why.append("Context: " + ", ".join(ctx) + ".")
    flags = []
    if c.late:
        flags.append("late: the stock had already moved more than 2 ATR on the news")
    if c.reaction_state == "priced_in":
        flags.append("the reaction was rated priced in")
    if c.conviction == "Low":
        flags.append("Low conviction: the smallest risk")
    if flags:
        why.append("Warning signs: " + "; ".join(flags) + ".")
    mods = [v for v in (cand.veto_results if cand is not None else []) or [] if v.get("action") == "modify"]
    if mods:
        why.append(
            "Vetoes that changed it: "
            + "; ".join(
                f"{v.get('name', '').replace('_', ' ')} ({v.get('reason') or 'modified'})" for v in mods
            )
            + "."
        )
    out.sections.append({"title": "Why it was issued", "items": why})

    # 2. the plan
    setup = SETUP_WORDS.get(c.setup, c.setup)
    plan = [
        f"{side} on {setup}, issued {_t(c.approved_at)}; entry {_t(c.entry_from or c.approved_at)} to "
        f"{_t(c.valid_until)}, flat by {_t(c.force_exit_at)}.",
        f"Entry zone {_p(lv.entry_low)} – {_p(lv.entry_high)} (worst fill {_p(lv.entry)}), stop {_p(lv.sl)}, "
        f"R = {_p(lv.r)} a share; TP1 {_p(lv.targets[0]) if lv.targets else '–'}"
        + (f", {len(lv.targets)} targets up to {_p(lv.targets[-1])}" if len(lv.targets) > 1 else "")
        + ".",
        f"{c.qty:,} shares, value {_inr(c.qty * lv.entry)}, "
        f"risk {_inr(c.risk_amount)} (planned {c.risk_pct}% of capital)"
        + (f"; size set by {CAPPED.get(c.qty_capped_by, c.qty_capped_by)}" if c.qty_capped_by else "")
        + ".",
    ]
    if (planned.entry_low, planned.entry_high, planned.sl) != (lv.entry_low, lv.entry_high, lv.sl):
        plan.append(
            f"The zone moved with the trend while it waited (entry mode follow): first "
            f"{_p(planned.entry_low)} – {_p(planned.entry_high)}, stop {_p(planned.sl)}."
        )
    out.sections.append({"title": "The plan", "items": plan})

    # 3. what happened
    start = c.entry_from or c.approved_at
    after = day_after(lv, bars, start, close)
    hap = [f"{_t(ts)} {_event(st)}" + (f" at {_p(px)}" if px is not None and st not in NO_ENTRY else "")
           for ts, st, px in events]  # fmt: skip
    if record:
        hap.insert(0, f"Record only: {record}, so it was never a trade. What follows is what its plan did.")
    if c.status == "cancelled" and c.cancel_reason == "trend_guard" and guard_point is not None:
        g = guard_point
        line = "VWAP" if (g.close > g.vwap if not long else g.close < g.vwap) else "EMA21"
        level = g.vwap if line == "VWAP" else g.ema21
        hap.append(
            f"The {_t(g.at)} candle closed at {_p(g.close)}, {abs(g.close - level):.2f} "
            f"{'above' if not long else 'below'} {line} ({_p(level)}): "
            "the guard read that as the trend breaking."
        )
    elif c.status in ("expired", "missed", "cancelled") and after and after["nearest"] is not None:
        n = after["nearest"]
        hap.append(
            "The price touched the zone, but the card did not fill."
            if n == 0
            else f"The nearest the price came to the zone while the card could fill: {n:.2f} away "
            f"({n / lv.entry * 100:.2f}%, {n / lv.r:.1f}R)."
        )
    if journal is not None and journal.entry_fill is not None:
        how = "paper" if journal.source == "paper" else "Kite"
        line = f"Your fills ({how}): {journal.entry_qty} in at {_p(journal.entry_fill)}"
        if journal.exit_fill is not None and journal.entry_qty:
            pnl = (journal.exit_fill - journal.entry_fill) * journal.entry_qty * c.direction
            line += f", out at {_p(journal.exit_fill)}: {_inr(pnl)} before charges"
        hap.append(line + ".")
    out.sections.append({"title": "What happened", "items": hap or ["No lifecycle recorded."]})

    # 4. the rest of the day
    if after:
        rest = [
            f"From {_t(start)} to {_t(after['last_ts'])}: high {_p(after['high'])}, low {_p(after['low'])}, "
            f"last {_p(after['close'])}.",
            f"Best move in the card's direction from the worst fill: {_r(after['best_r'])}; "
            + (f"worst move against it: {_r(-after['adverse_r'])}." if after["adverse_r"] >= 0.005
               else "it never traded against the worst fill."),
            (f"TP1 ({_p(lv.targets[0])}) traded at {_t(after['tp1_at'])}." if after["tp1_at"]
             else f"TP1 ({_p(lv.targets[0])}) never traded." if lv.targets else ""),
        ]  # fmt: skip
        out.sections.append({"title": "The rest of the day", "items": [x for x in rest if x]})

    # 5. the other entry modes
    entry = (cand.shadow or {}).get("entry") if cand is not None and isinstance(cand.shadow, dict) else None
    variants: dict[str, list] = (entry or {}).get("variants") or {}
    if variants:

        def label(v: list) -> str:
            return (
                f"{STATUS_WORDS.get(v[0], v[0])} {_r(v[1])}" if v[0] not in NO_ENTRY else STATUS_WORDS[v[0]]
            )

        groups: dict[str, list[str]] = {}  # the same result: one line, its modes listed
        for name, v in sorted(variants.items(), key=lambda kv: -(kv[1][1] or 0)):
            groups.setdefault(label(v), []).append(name + (" (live)" if name == live_variant else ""))
        items = [f"{res}: {', '.join(names)}" for res, names in groups.items()]
        out.sections.append({"title": "Other entry modes (same plan, gross R)", "items": items})

    # 6. the review, for an entered card that closed
    if review is not None:
        kind = CAUSES.get(review.kind, {})
        cause = review.cause or review.llm_cause or review.suggested
        meaning = kind.get(cause, (cause,))[0] if cause else ""
        items = [
            f"Cause: {cause.replace('_', ' ')}: {meaning}" + ("" if review.cause else " (not confirmed yet)")
        ]
        if review.llm_reason:
            items.append(review.llm_reason)
        if review.notes:
            items.append(f"Your notes: {review.notes}")
        out.sections.append({"title": "Review", "items": items})

    out.takeaways = takeaways(c, lv, after, variants, live_variant, entered)
    return out


def takeaways(
    c: TradeCard, lv: Levels, after: dict | None, variants: dict[str, list], live_variant: str, entered: bool
) -> list[str]:
    """A few plain conclusions, in the order they matter."""
    out: list[str] = []
    best = after["best_r"] if after else None
    if c.record_only and entered and c.theoretical_r is not None:
        why = RECORD_WHY.get(c.record_only, "it came past the day's limits")
        out.append(f"Not a trade ({why}); as a trade it would have made {_r(c.theoretical_r)}.")
    if not entered and best is not None:
        if best >= 2:
            why = CANCEL_WHY.get(c.cancel_reason or "", "the price never came back to the entry zone")
            out.append(
                f"The idea was right: the price moved {best:.1f}R in the card's direction, but there was no "
                f"entry because {why}."
            )
        elif best < 1:
            out.append(
                "No entry, and the price did not move far in the card's direction either: nothing was lost."
            )
    if entered and c.status == "sl":
        mins = (c.closed_at - c.triggered_at).total_seconds() / 60 if c.closed_at and c.triggered_at else None
        line = "Stopped out" + (f" {mins:.0f} min after the entry" if mins is not None else "")
        if best is not None and best >= 2:
            line += f", although the price later moved {best:.1f}R the card's way: the stop was too close"
        out.append(line + ".")
        if c.late or c.reaction_state == "priced_in":
            out.append("The warning signs were there: the move was late or rated priced in.")
    if entered and (c.theoretical_r or 0) > 0:
        out.append(f"Worked: {_r(c.theoretical_r)} for the plan as issued.")
    live = variants.get(live_variant)
    if variants and live is not None:
        name, top = max(variants.items(), key=lambda kv: kv[1][1] or 0)
        if (top[1] or 0) - (live[1] or 0) >= 1 and name != live_variant:
            out.append(
                f"Entry mode {name} would have made {_r(top[1])}, against "
                + (f"{_r(live[1])}" if live[0] not in NO_ENTRY else "no trade")
                + " for the live mode."
            )
    if c.qty_capped_by == "capital":
        out.append(
            f"The size was cut to {c.qty:,} shares (risk {_inr(c.risk_amount)}) by the capital free in the "
            "pool when it was issued."
        )
    elif c.qty_capped_by == "pool_share":
        risk = _inr(c.risk_amount)
        out.append(f"The size was cut to {c.qty:,} shares (risk {risk}) by its share of the pool.")
    return out


async def card_debrief(s: AsyncSession, cfg: AppConfig, card_id: int, now: datetime) -> Debrief | None:
    """The debrief of a card, once its day's market has closed and the card is final; None: no such card."""
    c = await s.get(TradeCard, card_id)
    if c is None:
        return None
    close = datetime.combine(c.trading_day, cfg.session.market_close, tzinfo=IST)
    if now < close:
        return Debrief(available=False, note=f"The debrief is ready after the close ({_t(close)} IST).")
    if c.status not in FINAL:
        return Debrief(available=False, note="The card is still open.")
    cand = await s.get(Candidate, c.candidate_id)
    events = [(e.ts, e.status, e.price) for e in await repo.card_events(s, [c.id])]
    journal = (await repo.journal_for(s, [c.id])).get(c.id)
    review = await learning_repo.get_review(s, c.id)
    bars = await repo.minute_bars(s, c.symbol, c.approved_at, close + timedelta(minutes=2), 0)
    guard_point = None
    if c.status == "cancelled" and c.cancel_reason == "trend_guard" and c.status_at is not None:
        trend = await trend_as_of(s, cfg, c.symbol, c.approved_at, c.status_at + timedelta(minutes=1))
        guard_point = next((p for p in trend if p.at == c.status_at), None)
    return build(c, cand, events, journal, review, bars, close, cfg.strategy.entry.live_variant, guard_point)


__all__ = ["Debrief", "build", "card_debrief", "day_after", "takeaways"]
