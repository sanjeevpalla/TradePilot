"""Ranker, selector, conviction and card decision (Spec v2 §9; HLD §5.4), pure.

Every ticker with a non-zero S becomes a candidate and is stored, whether it is selected or not, with the
reason it stopped. Qualifying candidates are taken in rank order (highest Score for Long, lowest for Short)
through the battle plan and the veto chain; those that pass become cards: up to ``cards_per_side`` a day
(``card_limit`` per_side), or every one until ``max_taken`` trades are taken (``card_limit`` taken).
Past that limit, or with no capital free in the pool, a card is still issued and tracked, for the record
only (``record_only``): never sent as a trade, filled or counted, but kept for the History page and analysis.
Reaction, regime and evidence are recorded but do not change the score (HLD decision 18), except
that a "late" card has S halved and conviction Low (Spec v2 §7.5) unless its technicals confirm the news (T at
least ``t_min`` in the news direction): the market has reacted and is still moving, so the news keeps its
full weight and the card its normal conviction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from zoneinfo import ZoneInfo

from app.core.config import CONVICTIONS, StrategyConfig, VetoConfig
from app.quant.service import Technicals
from app.reaction.features import Reaction
from app.research.sentiment import Contribution
from app.strategy.plan import Plan, Size, battle_plan, pool_slots, position_size
from app.strategy.vetoes import MarketState, OptionFlow, TickerState, VetoResult, run_vetoes


@dataclass
class TickerInput:
    symbol: str
    s_raw: float
    strongest: Contribution | None
    tech: Technicals | None
    reaction: Reaction | None = None
    ltp: float | None = None  # live price (new_cluster runs); else the last 5-minute close
    adv_cr: float | None = None
    in_ban: bool = False
    surveillance: str | None = None
    band: tuple[float, float] | None = None
    spread_pct: float | None = None
    results_today: bool = False
    avg_5m_value: float | None = None
    tick: float = 0.05
    gap_explained: bool = False  # a corporate action goes ex today
    options: OptionFlow | None = None  # the stock's option chain near the price (veto 9)


@dataclass
class DayState:
    cards: dict[int, int] = field(default_factory=dict)  # direction -> cards issued today
    carded: set[str] = field(default_factory=set)  # symbols whose card today blocks another (see day_state)
    per_symbol: dict[str, int] = field(default_factory=dict)  # symbol -> cards issued today
    stopped: set[str] = field(default_factory=set)  # symbols stopped out today
    stops: int = 0
    loss_r: float = 0.0
    taken: int = 0  # trades taken today (card_limit taken)
    deployed: float = 0.0  # Rs of position value in open trades (capital pool)


@dataclass
class Decision:
    symbol: str
    direction: int  # +1 Long / -1 Short / 0 when S is zero
    s: float  # after the late halving
    s_raw: float
    t: float | None
    score: float | None
    late: bool
    evidence_grade: str | None
    status: str  # card / vetoed / not_selected / no_technicals
    reason: str
    rank: int | None = None
    plan: Plan | None = None
    size: Size | None = None
    conviction: str | None = None
    vetoes: list[VetoResult] = field(default_factory=list)
    reaction: Reaction | None = None
    tech: Technicals | None = None
    strongest: Contribution | None = None
    price: float | None = None
    t_confirms: bool = False  # T at least t_min in the news direction (a late card is then not penalised)
    record_only: str | None = None  # a card past the day's limits: trade_limit / card_limit / capital

    @property
    def selected(self) -> bool:
        return self.status == "card"


def step(conviction: str, n: int) -> str:
    i = max(0, min(len(CONVICTIONS) - 1, CONVICTIONS.index(conviction) + n))
    return CONVICTIONS[i]


def conviction_for(
    score: float, sc: StrategyConfig, *, bias_label: str | None, direction: int, clean: bool, late: bool,
    bias_conflict: bool, grade: str | None, llm_cap: bool = False, derivative_conflict: bool = False,
) -> str:  # fmt: skip
    """Spec v2 §9.2, then capped by the evidence grade (HLD §5.3.1) and, while the LLM is down or the
    market bias has no geo-risk flag, at Medium (``llm_cap``, HLD §11)."""
    a = abs(score)
    agrees = bias_label == ("bullish" if direction > 0 else "bearish")
    if a >= sc.high_at and clean and agrees:
        c = "High"
    elif a >= sc.medium_at:
        c = "Medium"
    else:
        c = "Low"
    if bias_label in (None, "neutral") and c == "High":
        c = "Medium"
    if bias_conflict:
        c = step(c, -1)
    if derivative_conflict:  # veto 9 modify: option writers or FIIs against the trade
        c = step(c, -1)
    if late:
        c = "Low"
    if grade != "A" and c == "High":
        c = "Medium"  # grade B (or not yet graded) caps conviction at Medium
    if llm_cap and c == "High":
        c = "Medium"
    return c


def decide(
    inputs: list[TickerInput],
    market: MarketState,
    day: DayState,
    sc: StrategyConfig,
    vc: VetoConfig,
    tz: ZoneInfo,
    *,
    late_s_multiplier: float = 0.5,  # reaction.late_s_multiplier (Spec v2 §7.5)
    gap_pct: float | None = None,  # guard.unexplained_gap_pct (HLD §11): such a stock is excluded today
    max_bar_age_s: float | None = None,  # quant.max_bar_age_s: older newest candle = no fresh technicals
) -> list[Decision]:
    out: list[Decision] = []
    ranked: list[Decision] = []
    for x in inputs:
        late = bool(x.reaction and x.reaction.late)
        news = (x.s_raw > 0) - (x.s_raw < 0)
        confirms = x.tech is not None and news != 0 and news * x.tech.score.t >= sc.t_min
        halved = late and not confirms  # late but T confirms the news: S kept whole
        s = x.s_raw * (late_s_multiplier if halved else 1.0)
        grade = x.strongest.evidence_grade if x.strongest else None
        sign = (s > 0) - (s < 0)
        d = Decision(x.symbol, sign, round(s, 4), x.s_raw, None, None, late, grade, "not_selected", "",
                     reaction=x.reaction, tech=x.tech, strongest=x.strongest,
                     t_confirms=confirms)  # fmt: skip
        out.append(d)
        if x.tech is None:
            d.status, d.reason = "no_technicals", "no closed 5-minute candle today"
            continue
        closed = x.tech.bar_ts + timedelta(minutes=5)
        if max_bar_age_s is not None and (x.tech.as_of - closed).total_seconds() > max_bar_age_s:
            d.status = "no_technicals"
            d.reason = f"no 5-minute candle since {closed.astimezone(tz):%H:%M} (feed gap or halt)"
            continue
        gap = x.tech.gap_pct
        if gap_pct is not None and gap is not None and abs(gap) > gap_pct and not x.gap_explained:
            d.status = "excluded"
            d.reason = f"unexplained gap {gap:+.1f}% from the previous close: excluded today"
            continue
        d.t = x.tech.score.t
        d.score = round(sc.s_weight * s + sc.t_weight * d.t, 4)
        d.price = x.ltp or x.tech.price
        sign = d.direction
        if sign == 0:
            d.reason = "S is zero"
        elif abs(s) < sc.s_min:
            d.reason = f"|S| {abs(s):.2f} < {sc.s_min}" + (" (halved: late)" if halved else "")
        elif sign * d.t < sc.t_min:
            d.reason = f"T {d.t:+.2f} does not confirm (needs {'≥ +' if sign > 0 else '≤ -'}{sc.t_min})"
        elif grade == "C":
            d.reason = "evidence grade C"
        elif x.strongest is not None and x.strongest.event_type in sc.excluded_event_types:
            d.reason = f"event type {x.strongest.event_type} excluded (too fast to enter by hand)"
        elif x.symbol in day.stopped:
            d.reason = "stopped out on this stock today"
        elif x.symbol in day.carded:
            d.reason = "already has a card today"
        elif day.per_symbol.get(x.symbol, 0) >= sc.max_cards_per_stock:
            d.reason = f"{sc.max_cards_per_stock} cards on this stock today (max)"
        else:
            ranked.append(d)
    by_input = {x.symbol: x for x in inputs}
    for sign in (1, -1):
        side = sorted((d for d in ranked if d.direction == sign), key=lambda d: -sign * (d.score or 0))
        for rank, d in enumerate(side, 1):
            d.rank = rank
            x = by_input[d.symbol]
            if sc.card_limit == "taken":
                if day.taken >= sc.max_taken:
                    d.record_only = "trade_limit"
                    d.reason = f"record only: daily limit, {day.taken} of {sc.max_taken} trades taken"
            elif day.cards.get(sign, 0) >= sc.cards_per_side:
                d.record_only = "card_limit"
                d.reason = (
                    f"record only: daily limit of {sc.cards_per_side} {'Long' if sign > 0 else 'Short'} "
                    "card(s) reached"
                )
            _card(d, x, market, day, sc, vc, tz)
    return out


def _card(d: Decision, x: TickerInput, market: MarketState, day: DayState, sc, vc, tz) -> None:
    assert x.tech is not None and d.score is not None and d.price is not None
    d.plan = battle_plan(x.tech, d.direction, d.price, market.t, sc.plan, tz, x.tick)
    k = TickerState(x.symbol, d.direction, d.score, x.tech, d.plan, d.price, x.adv_cr, x.in_ban,
                    x.surveillance, x.band, x.spread_pct, x.results_today, x.options)  # fmt: skip
    d.vetoes = run_vetoes(market, k, vc, sc, tz)
    last = d.vetoes[-1]
    if last.action == "reject":
        d.status, d.reason = "vetoed", f"veto {last.n} {last.name}: {last.reason}"
        return
    mods = {v.n for v in d.vetoes if v.action == "modify"}
    assert d.plan is not None
    d.conviction = conviction_for(
        d.score, sc, bias_label=market.bias_label, direction=d.direction, clean=not (mods - {9}),
        late=d.late and not d.t_confirms,
        bias_conflict=10 in mods, grade=d.evidence_grade, llm_cap=market.conviction_cap is not None,
        derivative_conflict=9 in mods,
    )  # fmt: skip
    reduced = 4 in mods
    if reduced and d.conviction != "High":
        d.status, d.reason = (
            "vetoed",
            f"veto 4 directionless: only High conviction allowed (was {d.conviction})",
        )
        return
    pool = sc.capital * sc.pool_leverage
    # a record-only card holds no capital: sized as if the pool were free
    free = pool - day.deployed if sc.capital_pool and d.record_only is None else None
    share = pool / pool_slots(sc) if sc.capital_pool and sc.pool_split else None

    def size(free: float | None) -> Size:
        return position_size(d.plan, d.direction, d.conviction, sc, reduced=reduced,
                             avg_5m_value=x.avg_5m_value, free=free, share=share)  # fmt: skip

    d.size = size(free)
    if d.size.qty < 1 and d.size.capped_by == "capital":
        d.record_only = "capital"
        d.reason = f"record only: ₹{day.deployed:,.0f} of ₹{pool:,.0f} in open trades"
        d.size = size(None)
    if d.size.qty < 1:
        d.status, d.reason = "vetoed", f"size: quantity 0 (capped by {d.size.capped_by})"
        return
    if market.paused:
        d.status, d.reason = "vetoed", f"kill switch: cards paused ({market.paused})"
        return
    if market.guard:
        d.status, d.reason = "vetoed", f"system pause: {market.guard}"
        return
    d.status = "card"
    if d.record_only is None:
        d.reason = ""
        day.cards[d.direction] = day.cards.get(d.direction, 0) + 1
    day.carded.add(d.symbol)
    day.per_symbol[d.symbol] = day.per_symbol.get(d.symbol, 0) + 1


def why_template(d: Decision) -> str:
    """The fallback "Why" sentence (HLD §5.6): only numbers from the inputs."""
    head = d.strongest.headline if d.strongest else "news"
    t = d.tech
    side = "above" if t and d.price is not None and d.price > t.vwap else "below"
    rv = f", {t.rvol:.1f}x volume" if t and t.rvol is not None else ""
    return f"{head.rstrip('.')}; price {side} VWAP{rv} (S {d.s:+.2f}, T {d.t:+.2f})."


__all__ = ["DayState", "Decision", "TickerInput", "conviction_for", "decide", "why_template"]
