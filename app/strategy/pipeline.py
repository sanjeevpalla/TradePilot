"""One pipeline run (HLD §6, §7.2): read every input as of ``t``, decide, store candidates and cards.

The graph of HLD §6.1 is linear, so it is written as plain steps; ``pipeline_run`` is the checkpoint (a
crashed run is left ``failed`` with its error). Every read is point in time at the run's ``ts``, live and
in replay alike. The "Why" sentence is the template for now; the LLM explainer arrives with delivery
(milestone 7, `app.delivery`) and runs outside the run lock, triggered by `cards.new`.
"""

from __future__ import annotations

import contextlib
import logging
import math
import time as _time
from dataclasses import asdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import PipelineRun
from app.db.repos import health as health_repo
from app.db.repos import intel as intel_repo
from app.db.repos import market as market_repo
from app.db.repos import strategy as repo
from app.delivery.tracking import current_trader_delay
from app.ingest.calendar import TradingCalendar
from app.intel.regime import regime_as_of
from app.quant import indicators as ind
from app.quant.service import technicals_as_of
from app.reaction.service import reaction_as_of
from app.research.service import sentiment_as_of
from app.strategy.engine import DayState, Decision, TickerInput, decide, why_template
from app.strategy.plan import battle_plan
from app.strategy.vetoes import MarketState, OptionFlow, fii_positioning

log = logging.getLogger("app.strategy")

CARDS_STREAM = "cards.new"


def _clean(v):
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_clean(x) for x in v]
    return v


def _json(x) -> dict | None:
    """A dataclass as JSONB: datetimes as ISO text, NaN as null (Postgres JSON has no NaN)."""
    return None if x is None else _clean(asdict(x))


async def market_state(session: AsyncSession, cfg: AppConfig, t: datetime, bias_label: str | None,
                       day: DayState) -> MarketState:  # fmt: skip
    """Nifty ADX(14, 5-min) and the first-hour range (09:15-10:15, or so far) for veto 4."""
    tz = ZoneInfo(cfg.timezone)
    delay = cfg.market_data.candle_available_delay_s
    bars = await market_repo.candles_as_of(session, "NIFTY", "5m", t, 75 * 3, delay)
    adx = rng = None
    if len(bars) >= 30:
        a = ind.adx([b.h for b in bars], [b.l for b in bars], [b.c for b in bars], 14)[-1]
        adx = float(a) if a == a else None
    today = t.astimezone(tz).date()
    first = [
        b for b in bars if b.ts.astimezone(tz).date() == today and b.ts.astimezone(tz).time() < time(10, 15)
    ]
    if first:
        rng = (max(b.h for b in first) - min(b.l for b in first)) / first[0].o * 100
    vc = cfg.vetoes
    fii = fii_positioning(await market_repo.fii_index_long_share(session, today, vc.fii_lookback_days + 1))
    return MarketState(t, bias_label, day.stops, day.loss_r, adx, rng, fii=fii)


async def conviction_cap(session: AsyncSession, cfg: AppConfig, t: datetime, bias) -> str | None:
    """Why conviction is capped at Medium at ``t`` (HLD §11), point in time; None when it is not:
    the market bias was computed without the geo-risk flag, or the LLM's latest call failed."""
    if bias is not None and not bias.geo_available:
        return "market bias without the geo-risk flag (LLM unavailable at its run)"
    if not cfg.llm.enabled:
        return None  # off by choice: every reading is FinBERT-only, so grades stay below A already
    failed = await health_repo.llm_failing(session, t, timedelta(minutes=cfg.llm.outage_window_min))
    if failed is None:
        return None
    at = failed.ts.astimezone(ZoneInfo(cfg.timezone))
    return f"LLM down: {failed.task} {failed.status} at {at:%H:%M}"


NO_ENTRY_ENDS = ("expired", "missed")  # the card ended with no trade: the stock may get a new card


async def day_state(
    session: AsyncSession, day, t: datetime, replay_id: int | None = None, recard: bool = True
) -> DayState:
    """The day's cards by ``t``. A card that expired or was missed by ``t`` blocks no new card on its stock
    when ``recard`` (strategy.recard_after_no_entry); it still counts towards max_cards_per_stock."""
    st = DayState()
    for c in await repo.cards_as_of(session, day, t, replay_id):
        st.per_symbol[c.symbol] = st.per_symbol.get(c.symbol, 0) + 1
        ended = c.status in NO_ENTRY_ENDS and c.status_at is not None and c.status_at <= t
        if not (recard and ended):
            st.carded.add(c.symbol)  # one card a stock, record-only ones included
        if c.record_only:
            continue  # never a trade: no limit, loss or stop counts it
        st.cards[c.direction] = st.cards.get(c.direction, 0) + 1
        if c.status in repo.CLOSED_LOSS and c.status_at is not None and c.status_at <= t:
            st.stopped.add(c.symbol)
            st.stops += 1
            st.loss_r += 1.0
    st.taken = await repo.taken_count(session, day, t, replay_id)
    st.deployed = await repo.deployed_value(session, day, t, replay_id)
    return st


async def gather(
    session: AsyncSession, cfg: AppConfig, calendar: TradingCalendar, t: datetime, scope: set[str] | None,
    redis: Redis | None, live: Redis | None = None,
) -> list[TickerInput]:  # fmt: skip
    """``redis``: LTP for a news run; ``live``: the live feed's spreads (veto 6). Replays pass neither: the
    spread is not recorded, while the price band (veto 7) is read point in time from ``price_band``."""
    tz = ZoneInfo(cfg.timezone)
    today = t.astimezone(tz).date()
    sent = await sentiment_as_of(session, cfg, calendar, t)
    uni = await repo.universe_map(session, today)
    syms = [
        s for s, ts in sent.items() if ts.s != 0 and (not uni or s in uni) and (scope is None or s in scope)
    ]
    if not syms:
        return []
    ticks = await repo.ticks(session, syms)
    results = await repo.results_today(session, syms, today, t)
    ex = await repo.ex_today(session, syms, today, t)
    avg5 = await repo.avg_5m_value(
        session, syms, t, cfg.quant.rvol_days, cfg.market_data.candle_available_delay_s
    )
    ltps: dict[str, float] = {}
    if redis is not None:
        with contextlib.suppress(Exception):
            vals = await redis.mget([f"ltp:{s}" for s in syms])
            ltps = {s: float(v) for s, v in zip(syms, vals, strict=True) if v}
    spreads: dict[str, float] = {}
    if live is not None:
        with contextlib.suppress(Exception):
            vals = await live.mget([f"spread:{s}" for s in syms])
            spreads = {s: float(v) for s, v in zip(syms, vals, strict=True) if v}
    bands = await market_repo.bands_as_of(session, syms, t, datetime.combine(today, time(0), tz))
    vc = cfg.vetoes
    flows = await market_repo.option_flow_as_of(
        session, syms, t, timedelta(minutes=vc.oc_max_age_min), vc.oc_strikes
    )
    out: list[TickerInput] = []
    for sym in syms:
        ts = sent[sym]
        top = ts.strongest
        tech = await technicals_as_of(session, cfg, sym, t)
        reaction = None
        if top is not None and tech is not None:
            found = await reaction_as_of(session, cfg, calendar, top.cluster_id, t, symbol=sym)
            reaction = found[1][0] if found and found[1] else None
        u = uni.get(sym)
        surv = (u.gsm_stage or u.asm_stage) if u else None
        out.append(
            TickerInput(
                sym,
                ts.s,
                top,
                tech,
                reaction,
                ltp=ltps.get(sym),
                adv_cr=u.adv_cr if u else None,
                in_ban=bool(u and u.in_ban),
                surveillance=surv,
                results_today=sym in results,
                avg_5m_value=avg5.get(sym),
                tick=ticks.get(sym, 0.05),
                gap_explained=sym in ex,
                band=bands.get(sym),
                spread_pct=spreads.get(sym),
                options=OptionFlow(*flows[sym]) if sym in flows else None,
            )  # fmt: skip
        )
    return out


async def run_pipeline(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    calendar: TradingCalendar,
    t: datetime,
    trigger: str,
    *,
    scope: set[str] | None = None,
    redis: Redis | None = None,
    replay_id: int | None = None,
    paused: str | None = None,
    guard: str | None = None,
) -> PipelineRun:
    """``replay_id``: the run belongs to a replay (its rows are kept apart from live ones). ``paused``: the
    kill switch is on; ``guard``: the system guard pauses cards (HLD §11). Either way candidates are still
    evaluated and priced, but none becomes a card."""
    tz = ZoneInfo(cfg.timezone)
    today = t.astimezone(tz).date()
    t0 = _time.monotonic()
    async with sessions.begin() as s:
        run = await repo.add_run(s, ts=t, trading_day=today, trigger=trigger, config_version=config_version,
                                 scope=sorted(scope) if scope else None, status="running",
                                 replay_id=replay_id)  # fmt: skip
    run_id = run.id
    try:
        async with sessions() as s:
            bias = await intel_repo.bias_as_of(s, today, t)
            regime = await regime_as_of(s, cfg, t)
            day = await day_state(s, today, t, replay_id, cfg.strategy.recard_after_no_entry)
            m = await market_state(s, cfg, t, bias.label if bias else None, day)
            m.paused, m.guard = paused, guard
            m.conviction_cap = await conviction_cap(s, cfg, t, bias)
            inputs = await gather(
                s, cfg, calendar, t, scope, redis if trigger == "new_cluster" else None, redis
            )
            wait = timedelta(seconds=(await current_trader_delay(s, cfg)).seconds)
        decisions = decide(
            inputs,
            m,
            day,
            cfg.strategy,
            cfg.vetoes,
            tz,
            late_s_multiplier=cfg.reaction.late_s_multiplier,
            gap_pct=cfg.guard.unexplained_gap_pct,
            max_bar_age_s=cfg.quant.max_bar_age_s,
        )
        ticks = {x.symbol: x.tick for x in inputs}
        market = {
            "bias_id": bias.id if bias else None,
            "bias_score": bias.score if bias else None,
            "regime": _json(regime),
            "nifty_adx5": m.nifty_adx5,
            "first_hour_range_pct": m.first_hour_range_pct,
            "stops_today": day.stops,
            "taken_today": day.taken,
            "deployed": day.deployed,
            "cards_before": {str(k): v for k, v in day.cards.items()},
            "paused": paused,
            "guard": guard,
            "conviction_cap": m.conviction_cap,
        }
        cards = []
        async with sessions.begin() as s:
            for d in decisions:
                row = _candidate_row(d, run_id, t, today, regime.label)
                row |= {"replay_id": replay_id, "shadow": shadow(d, cfg, t, tz, ticks.get(d.symbol, 0.05))}
                cand = await repo.add_candidate(s, **row)
                if d.selected:
                    card = _card_row(d, cand.id, t, today, bias, regime.label) | {"replay_id": replay_id}
                    card["tradable_from"] = t + wait  # live cards: reset to sent + delay on delivery
                    if replay_id is not None or d.record_only:
                        card["sent_at"] = t  # replays and record-only cards deliver nothing
                    cards.append(await repo.add_card(s, **card))
            await repo.finish_run(
                s, run_id, status="done", bias_label=bias.label if bias else None, regime=regime.label,
                event_day=regime.event_day, market=market, candidates=len(decisions), cards=len(cards),
                duration_ms=int((_time.monotonic() - t0) * 1000),
            )  # fmt: skip
        if redis is not None and replay_id is None:
            for c in cards:
                with contextlib.suppress(Exception):
                    await redis.xadd(CARDS_STREAM, {"card_id": c.id, "symbol": c.symbol}, maxlen=10_000)
        for c in cards if replay_id is None else []:
            log.info("trade card", extra={"card_id": c.id, "symbol": c.symbol, "direction": c.direction,
                                          "conviction": c.conviction, "alert": True})  # fmt: skip
    except Exception as e:
        async with sessions.begin() as s:
            await repo.finish_run(s, run_id, status="failed", error=f"{type(e).__name__}: {e}"[:2000],
                                  duration_ms=int((_time.monotonic() - t0) * 1000))  # fmt: skip
        raise
    async with sessions() as s:
        return await s.get(PipelineRun, run_id)  # type: ignore[return-value]


def shadow(d: Decision, cfg: AppConfig, t: datetime, tz, tick: float) -> dict | None:
    """Battle plans in both directions for every candidate with technicals, so baselines and alternative
    scorers (HLD §10.2) can be priced on the same SL/TP logic, whatever the champion chose."""
    if d.tech is None or d.price is None:
        return None
    plans = {str(k): _json(battle_plan(d.tech, k, d.price, t, cfg.strategy.plan, tz, tick)) for k in (1, -1)}
    if not any(plans.values()):
        return None
    rvol = d.tech.rvol
    return {"plans": plans, "rvol": None if rvol is None or rvol != rvol else rvol, "outcomes": {}}


def _candidate_row(d: Decision, run_id: int, t: datetime, day, regime: str) -> dict:
    top = d.strongest
    return dict(
        run_id=run_id, ts=t, trading_day=day, symbol=d.symbol, direction=d.direction, s=d.s, s_raw=d.s_raw,
        t=d.t, score=d.score, late=d.late, cluster_id=top.cluster_id if top else None,
        cluster_version=top.version if top else None, evidence_grade=d.evidence_grade,
        reaction=_json(d.reaction), regime=regime, technicals=_json(d.tech), plan=_json(d.plan),
        veto_results=[v.as_dict() for v in d.vetoes], status=d.status, reason=d.reason, rank=d.rank,
        conviction=d.conviction, price=d.price, selected=d.selected,
    )  # fmt: skip


def _card_row(d: Decision, cand_id: int, t: datetime, day, bias, regime: str) -> dict:
    p, z = d.plan, d.size
    assert p is not None and z is not None and d.conviction and d.t is not None and d.score is not None
    return dict(
        candidate_id=cand_id, trading_day=day, symbol=d.symbol, direction=d.direction, setup=p.setup,
        entry_low=p.entry_low, entry_high=p.entry_high, sl=p.sl,
        targets=p.targets, targets_basis=p.targets_basis, r=p.r,
        qty=z.qty, risk_amount=z.risk_amount, risk_pct=z.risk_pct, capital_free=z.free,
        qty_capped_by=z.capped_by, conviction=d.conviction,
        evidence_grade=d.evidence_grade, s=d.s, t=d.t, score=d.score, late=d.late,
        bias_label=bias.label if bias else None, regime=regime,
        reaction_state=d.reaction.state if d.reaction else None, why=why_template(d), why_source="template",
        cluster_id=d.strongest.cluster_id if d.strongest else None, status="new", approved_at=t,
        valid_until=p.valid_until, force_exit_at=p.force_exit_at, entry_from=p.entry_from, status_at=t,
        record_only=d.record_only,
    )  # fmt: skip
