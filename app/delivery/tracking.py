"""Card lifecycle service (HLD §7.3) and veto counterfactuals (HLD §10.2).

``track_cards`` replays each open card of the day over its closed 1-minute candles (point in time at ``t``)
and stores what changed: one ``card_event`` per status, the card's current status, and its theoretical R
once final. ``price_candidates`` does the same for every candidate that had a battle plan but was not
issued (vetoed / not selected), once the day's trading is over, so the metrics can say what each veto cost
or saved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import Journal, TradeCard
from app.db.repos import delivery as repo
from app.db.repos import settings as settings_repo
from app.db.repos import strategy as strategy_repo
from app.delivery.tracker import Levels, Track, apply_cutoff, cancelled, daily_cutoff, fit_qty, track
from app.metrics.latency import TraderDelay, trader_delay


@dataclass(frozen=True)
class Change:
    card_id: int
    symbol: str
    status: str
    ts: datetime
    price: float | None


async def current_trader_delay(s: AsyncSession, cfg: AppConfig) -> TraderDelay:
    """The delay from a card sent to the trader's fill used for realistic fills (HLD §10.0)."""
    return trader_delay(await repo.fill_delays(s), cfg.latency)


def card_levels(c: TradeCard) -> Levels:
    return Levels(
        c.direction, c.entry_low, c.entry_high, c.sl, tuple(c.targets), c.valid_until, c.force_exit_at,
        c.tradable_from, c.entry_from,
    )  # fmt: skip


def plan_levels(direction: int, plan: dict, tradable_from: datetime | None = None) -> Levels:
    return Levels(
        direction,
        float(plan["entry_low"]),
        float(plan["entry_high"]),
        float(plan["sl"]),
        tuple(float(x) for x in (plan.get("targets") or [plan["tp1"], plan["tp2"]])),
        datetime.fromisoformat(plan["valid_until"]),
        datetime.fromisoformat(plan["force_exit_at"]),
        tradable_from,
        datetime.fromisoformat(plan["entry_from"]) if plan.get("entry_from") else None,  # plans since 0021
    )


@dataclass(frozen=True)
class _Limits:
    card_limit: str
    max_taken: int
    pool: float | None  # Rs of position value (capital x pool leverage); None: no capital pool


async def _limits(s: AsyncSession, cfg: AppConfig, replay_id: int | None) -> _Limits:
    """The day's trade limit and capital pool: live, the Settings page's values when set; a replay, its
    own config."""
    sc = cfg.strategy
    stored = await settings_repo.current(s) if replay_id is None else {}

    def get(key: str, default):
        return stored.get(f"strategy.{key}", default)

    pool = float(get("capital", sc.capital)) * float(get("pool_leverage", sc.pool_leverage))
    return _Limits(
        get("card_limit", sc.card_limit),
        int(get("max_taken", sc.max_taken)),
        pool if get("capital_pool", sc.capital_pool) else None,
    )


def _card_values(tr: Track) -> dict:
    v: dict = {"status": tr.status}
    if tr.events:
        v["status_at"] = tr.events[-1][0]
    if tr.triggered_at is not None:
        v["triggered_at"] = tr.triggered_at
    if tr.final:
        v |= {"closed_at": tr.closed_at, "exit_price": tr.exit_price, "theoretical_r": tr.r_multiple}
    v["targets_hit"] = tr.targets_hit
    return v


def paper_journal(c: TradeCard, lv: Levels, tr: Track) -> dict | None:
    """Journal fields of a card taken on paper at the tracker's fills: the whole quantity in at the worst
    fill of the zone when it triggers, out with the card (the average exit of the ladder, so P&L and R match
    the theoretical result). None while it has not triggered."""
    if tr.triggered_at is None:
        return None
    v: dict = {
        "taken": True, "source": "paper", "order_ts": tr.triggered_at, "entry_fill_ts": tr.triggered_at,
        "entry_fill": round(lv.entry, 4), "entry_qty": c.qty,
    }  # fmt: skip
    if tr.final and tr.r_multiple is not None:
        move = tr.r_multiple * c.r
        v |= {
            "exit_fill_ts": tr.closed_at, "exit_fill": round(lv.entry + lv.direction * move, 4),
            "exit_qty": c.qty, "exit_reason": tr.status, "pnl": round(move * c.qty, 2),
            "r_multiple": tr.r_multiple,
        }  # fmt: skip
    return v


def paper_may_write(row: Journal | None) -> bool:
    """The trader's own entry (Taken / Skipped) and Kite fills always win over paper."""
    return row is None or row.source == "paper" or (row.source != "kite" and row.taken is None)


async def track_cards(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    day,
    t: datetime,
    replay_id: int | None = None,
    *,
    auto_take: bool = False,
) -> list[Change]:
    """Advance every open card of ``day`` to ``t``; returns the new status changes, oldest first.
    ``auto_take`` (paper trading, live cards only) journals each triggered card at the tracker's fills.

    With ``card_limit: taken``, once the day's ``max_taken`` trades have filled (journal entry fills live,
    paper ones included; triggered entries in a replay), every card still waiting is ``cancelled``.

    Capital pool, where the system fills (paper auto-take, replays): each new entry, in fill order, gets
    the card's quantity cut to what the pool has left at that moment (a card is sized when issued, against
    the open trades then, and waiting cards hold none); with nothing left it is ``cancelled``, not a trade.
    A trader filling by hand cuts the quantity himself (the card's Telegram note)."""
    delay = cfg.market_data.candle_available_delay_s
    auto_take = auto_take and replay_id is None
    changes: list[Change] = []
    async with sessions.begin() as s:
        cards = await repo.open_cards(s, day, replay_id)
        rows = await repo.journal_for(s, [c.id for c in cards]) if auto_take and cards else {}
        tracked = []
        for c in cards:
            bars = await repo.minute_bars(s, c.symbol, c.approved_at, t, delay)
            lv = card_levels(c)
            tracked.append((c, lv, track(lv, bars, t)))
        lim = await _limits(s, cfg, replay_id)
        taken_limit = lim.card_limit == "taken"
        system_fills = replay_id is not None or auto_take  # an entry the tracker fills is a trade
        entries = (
            await strategy_repo.entry_times(s, day, t, replay_id)
            if tracked and (taken_limit or (system_fills and lim.pool is not None))
            else {}
        )
        no_room: dict[int, datetime] = {}  # cancelled at the fill: no capital left in the pool
        if system_fills:
            new = sorted(
                ((tr.triggered_at, c.id, c, lv, tr) for c, lv, tr in tracked
                 if tr.triggered_at is not None and c.id not in entries
                 and (replay_id is not None or paper_may_write(rows.get(c.id)))),
                key=lambda x: (x[0], x[1]),
            )  # fmt: skip
            held_now: list[tuple[datetime, datetime | None, float]] = []  # entries decided in this pass
            for ts, cid, c, lv, tr in new:
                prior = daily_cutoff(entries, lim.max_taken) if taken_limit else None
                if prior is not None and ts >= prior.at:
                    continue  # past the day's trades: cancelled by the cut-off below
                if lim.pool is not None:
                    held = await strategy_repo.deployed_value(s, day, ts, replay_id) + sum(
                        v for a, z, v in held_now if a <= ts and (z is None or z > ts)
                    )
                    q = fit_qty(c.qty, lim.pool - held, lv.entry)
                    if q < 1:
                        no_room[cid] = ts
                        continue
                    if q < c.qty:  # the card now shows what was taken
                        c.qty, c.risk_amount = q, round(q * c.r, 2)
                        c.qty_capped_by, c.capital_free = "capital", round(lim.pool - held, 2)
                    held_now.append((ts, tr.closed_at, q * lv.entry))
                entries[cid] = ts
        cut = daily_cutoff(entries, lim.max_taken) if taken_limit else None
        for c, lv, tr in tracked:
            if c.id in no_room:
                tr = cancelled(lv, no_room[c.id])
            else:
                tr = apply_cutoff(lv, tr, cut, c.id, c.approved_at)
            if auto_take and paper_may_write(rows.get(c.id)) and (v := paper_journal(c, lv, tr)):
                await repo.upsert_journal(s, c.id, t, **v)
            if not tr.events:
                continue
            new = set(await repo.add_events(s, c.id, tr.events))
            if not new:
                continue
            await repo.update_card(s, c.id, **_card_values(tr))
            changes += [Change(c.id, c.symbol, st, ts, px) for ts, st, px in tr.events if st in new]
    return sorted(changes, key=lambda x: x.ts)


def _outcome(lv: Levels, bars: list, t: datetime) -> tuple[str, float | None, int] | None:
    """(final status, theoretical R, exit orders), or None while still open."""
    if not bars:
        return "no_data", None, 0
    tr = track(lv, bars, t)
    return (tr.status, tr.r_multiple, tr.exit_orders) if tr.final else None


async def price_candidates(
    sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, day, t: datetime, replay_id: int | None = None
) -> int:
    """Theoretical outcome of each candidate's plan, and of its shadow plans in both directions, once the
    trading window is over by ``t`` (veto counterfactuals and baselines, HLD §10.2)."""
    delay = cfg.market_data.candle_available_delay_s
    n = 0
    async with sessions.begin() as s:
        wait = timedelta(seconds=(await current_trader_delay(s, cfg)).seconds)
        cache: dict[str, list] = {}
        for cand in await repo.untracked_candidates(s, day, replay_id):
            plans = {k: v for k, v in ((cand.shadow or {}).get("plans") or {}).items() if v}
            main = cand.plan if isinstance(cand.plan, dict) else None
            any_plan = main or next(iter(plans.values()), None)
            if any_plan is None or t < datetime.fromisoformat(any_plan["force_exit_at"]):
                continue  # still tradable: priced after the forced exit
            if cand.symbol not in cache:
                cache[cand.symbol] = await repo.minute_bars(s, cand.symbol, cand.ts, t, delay)
            bars = [b for b in cache[cand.symbol] if b.ts >= cand.ts]
            status, r = None, None
            start = cand.ts + wait  # as if issued: the trader could be in only after the delay
            if main:
                out = _outcome(plan_levels(cand.direction, main, start), bars, t)
                if out is None:
                    continue
                status, r, _ = out
            shadow = None
            if plans:
                outs = {k: _outcome(plan_levels(int(k), v, start), bars, t) for k, v in plans.items()}
                shadow = dict(cand.shadow or {}) | {"outcomes": {k: list(o) for k, o in outs.items() if o}}
            await repo.set_candidate_outcome(s, cand.id, status, r, t, shadow=shadow)
            n += 1
    return n


__all__ = ["Change", "card_levels", "current_trader_delay", "plan_levels", "price_candidates", "track_cards"]
