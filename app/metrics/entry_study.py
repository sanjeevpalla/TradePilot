"""Entry modes over history, technical setups only (``python -m app.metrics entry-study``).

Recorded news is too short to judge the entry variants, but candles go back a year. For every stock of the
universe and every trading day, the first setup in each direction is taken as the strategy would see it
at a 5-minute close (point in time): T at or beyond ``strategy.t_min`` in the trade's direction, inside the
veto 1 window, passing veto 8 (VWAP, EMA9 / EMA21, RSI) and veto 11 (stop within ``max_sl_pct``, no level
before TP1). Its battle plan is then priced under every ``strategy.entry.shadow`` variant on the day's
1-minute candles, tradable from the trader's delay (``latency``), after costs. No news, no futures OI
(veto 9) and no liquidity or ban vetoes: this compares ways of *entering* the same setups, it does not
measure the news edge.

Candles are back-adjusted for corporate actions as of the study's end. Stocks run in parallel processes.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.db.models import Candle, Universe
from app.db.repos.market import adjusted
from app.delivery import entry_modes as em
from app.delivery.tracker import Levels
from app.delivery.tracking import ran
from app.metrics import entry as cmp
from app.quant.service import BARS_PER_DAY, INDEX, compute, trend_points
from app.strategy.plan import battle_plan


class Bar(NamedTuple):
    ts: datetime
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    volume: float
    oi: float | None = None


@dataclass(frozen=True)
class Setup:
    day: date
    symbol: str
    direction: int
    setup: str  # pullback / breakout
    at: datetime
    run: bool
    variants: dict[str, list]
    tech: dict = field(default_factory=dict)  # T, its components and their inputs at the setup


def _bars(rows: Sequence[Candle]) -> list[Bar]:
    return [Bar(r.ts, r.o, r.h, r.l, r.c, float(r.volume or 0), r.oi) for r in rows]


def _v8(tech, d: int, rsi_hi: float, rsi_lo: float) -> bool:
    if d > 0:
        return tech.price >= tech.vwap and tech.ema9 >= tech.ema21 and tech.rsi <= rsi_hi
    return tech.price <= tech.vwap and tech.ema9 <= tech.ema21 and tech.rsi >= rsi_lo


def _tech(tech) -> dict:
    """What the setup's T was made of, so T can be checked against outcomes and other formulas tried."""
    raw = {
        k: getattr(tech, k)
        for k in ("price", "session_open", "vwap", "ema9", "ema21", "rsi", "atr", "rvol", "rs_pct")
    }
    return {"t": tech.score.t, "c": tech.score.components} | {
        k: None if v is None else round(float(v), 4) for k, v in raw.items()
    }


def study_symbol(
    symbol: str,
    bars5: list[Bar],
    bars1: list[Bar],
    index5: list[Bar],
    cfg: AppConfig,
    start: date,
    end: date,
    delay_s: float,
) -> list[Setup]:
    """Pure: the day's first setup per direction for one stock, priced under every entry variant."""
    tz = ZoneInfo(cfg.timezone)
    sc, vc, ec = cfg.strategy, cfg.vetoes, cfg.strategy.entry
    variants = [em.variant(n) for n in ec.shadow]
    n_hist = BARS_PER_DAY * (cfg.quant.rvol_days + 2)
    by_day1: dict[date, list[Bar]] = {}
    for b in bars1:
        by_day1.setdefault(b.ts.astimezone(tz).date(), []).append(b)
    idx_day: dict[date, list[Bar]] = {}
    for b in index5:
        idx_day.setdefault(b.ts.astimezone(tz).date(), []).append(b)
    day_of = [b.ts.astimezone(tz).date() for b in bars5]
    out: list[Setup] = []
    i = 0
    while i < len(bars5):
        day = day_of[i]
        j = i
        while j < len(bars5) and day_of[j] == day:
            j += 1  # bars5[i:j] is the day
        if not (start <= day <= end) or day not in by_day1:
            i = j
            continue
        need = {1, -1}
        for k in range(i, j):
            if not need:
                break
            t = bars5[k].ts + timedelta(minutes=5, seconds=delay_s)  # the run at this close
            local = t.astimezone(tz).time()
            if local < vc.start:
                continue
            if local > vc.end:
                break
            hist = bars5[max(0, k + 1 - n_hist) : k + 1]
            idx = [b for b in idx_day.get(day, []) if b.ts <= bars5[k].ts]
            tech = compute(symbol, t, hist, cfg, index_bars=idx)
            if tech is None or not tech.atr:
                continue
            for d in sorted(need):
                if d * tech.score.t < sc.t_min or not _v8(tech, d, vc.rsi_long_max, vc.rsi_short_min):
                    continue
                p = battle_plan(tech, d, tech.price, t, sc.plan, tz)
                if p is None or p.sl_pct > sc.plan.max_sl_pct or p.blocked_by:
                    continue
                need.discard(d)
                tradable = t + timedelta(seconds=cfg.latency.assumed_trader_delay_s)
                lv = Levels(d, p.entry_low, p.entry_high, p.sl, tuple(p.targets), p.valid_until,
                            p.force_exit_at, tradable, p.entry_from)  # fmt: skip
                day1 = [b for b in by_day1[day] if b.ts >= t]
                trend = trend_points(bars5[max(0, k + 1 - n_hist) : j], cfg, after=t)
                now = p.force_exit_at + timedelta(minutes=20)
                res: dict[str, list] = {}
                for v in variants:
                    tr, z = em.run(lv, v, day1, now, setup=p.setup, trend=trend, atr=tech.atr,
                                   tolerance_atr=ec.tolerance_atr,
                                   guard_buffer_atr=ec.guard_buffer_atr)  # fmt: skip
                    if tr.final:
                        res[v.name] = [tr.status, tr.r_multiple, tr.exit_orders, z.entry, round(z.r, 4)]
                out.append(Setup(day, symbol, d, p.setup, t, ran(lv, day1), res, _tech(tech)))
        i = j
    return out


def _run_one(args) -> list[Setup]:
    return study_symbol(*args)


async def load(
    s: AsyncSession, symbol: str, start: date, end: date, tz: ZoneInfo
) -> tuple[list[Bar], list[Bar]]:
    """5-minute candles from 35 days before ``start`` (indicator history) and 1-minute candles of the
    period, back-adjusted as of ``end``."""
    a = datetime.combine(start - timedelta(days=35), datetime.min.time(), tz)
    b = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
    a1 = datetime.combine(start, datetime.min.time(), tz)

    async def q(interval: str, frm: datetime) -> list[Bar]:
        stmt = (
            select(Candle)
            .where(Candle.symbol == symbol, Candle.interval == interval, Candle.ts >= frm, Candle.ts < b)
            .order_by(Candle.ts)
        )
        rows = list((await s.scalars(stmt)).all())
        return _bars(await adjusted(s, rows, b) if rows else rows)

    return await q("5m", a), await q("1m", a1)


async def run_study(
    sessions, cfg: AppConfig, start: date, end: date, *, symbols: list[str] | None = None, workers: int = 8,
    log=print,
) -> list[Setup]:  # fmt: skip
    tz = ZoneInfo(cfg.timezone)
    async with sessions() as s:
        if symbols is None:
            latest = await s.scalar(select(Universe.date).order_by(Universe.date.desc()).limit(1))
            symbols = sorted(await s.scalars(select(Universe.symbol).where(Universe.date == latest)))
        index5, _ = await load(s, INDEX, start, end, tz)
    delay = cfg.market_data.candle_available_delay_s
    out: list[Setup] = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pending = []
        for n, sym in enumerate(symbols, 1):
            async with sessions() as s:
                b5, b1 = await load(s, sym, start, end, tz)
            if not b5 or not b1:
                continue
            pending.append(pool.submit(_run_one, (sym, b5, b1, index5, cfg, start, end, delay)))
            if len(pending) >= workers * 2 or n == len(symbols):
                for f in pending:
                    out += f.result()
                pending = []
                log(f"{n}/{len(symbols)} stocks, {len(out)} setups")
        for f in pending:
            out += f.result()
    return out


def report(setups: Sequence[Setup], cfg: AppConfig) -> dict:
    ec = cfg.strategy.entry
    names = list(dict.fromkeys([ec.live_variant, *ec.shadow]))

    def rows(sel) -> list[dict]:
        pr = [cmp.Priced(x.day, x.symbol, x.direction, False, x.run, x.variants) for x in sel]
        return cmp.compare(pr, names, ec.live_variant, cfg.metrics.costs, cfg.strategy)

    halves = sorted({x.day for x in setups})
    mid = halves[len(halves) // 2] if halves else None
    return {
        "setups": len(setups),
        "all": rows(setups),
        "pullback": rows([x for x in setups if x.setup == "pullback"]),
        "breakout": rows([x for x in setups if x.setup == "breakout"]),
        "long": rows([x for x in setups if x.direction > 0]),
        "short": rows([x for x in setups if x.direction < 0]),
        "first half": rows([x for x in setups if mid and x.day < mid]),
        "second half": rows([x for x in setups if mid and x.day >= mid]),
    }


def dump(setups: Sequence[Setup], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for x in setups:
            f.write(json.dumps({"day": x.day.isoformat(), "symbol": x.symbol, "direction": x.direction,
                                "setup": x.setup, "at": x.at.isoformat(), "run": x.run,
                                "variants": x.variants, "tech": x.tech}) + "\n")  # fmt: skip


__all__ = ["Setup", "dump", "report", "run_study", "study_symbol"]
