"""Global Analyst (HLD §5.3; Spec v2 §7.6): the Daily Market Bias at 08:45, 11:00 and 13:00 IST, and again
when a macro cluster is assessed. Each run is appended to ``market_bias`` and is usable from its run time.

Inputs are read point in time from ``macro_snapshot`` (fetched by the run time). India VIX and the Nifty
close come from Kite candles when they exist, else from Yahoo (``INDIAVIX``, ``NIFTY_SPOT``). The
geopolitical risk-off flag comes from ``flag_geo_risk`` (LLM) over the recent macro clusters; without the
LLM the bias is computed from the rules alone and the run is marked ``geo_available = false``, which caps
conviction at Medium (HLD §9.2).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import MarketBias
from app.db.repos import intel as repo
from app.db.repos import market as market_repo
from app.intel.bias import GEO_REASON, Observation, compute_bias, geo_flag
from app.llm.client import LlmClient
from app.llm.tasks import Headline, flag_geo_risk

log = logging.getLogger("app.intel")

MACRO = [
    "SP500_FUT", "NASDAQ_FUT", "GIFT_NIFTY", "NIFTY_SPOT", "INDIAVIX", "USDINR", "BRENT", "FII_NET_CR",
    "GDELT_CONFLICT_EVENTS", "GDELT_INDIA_CONFLICT", "GDELT_SEVERE_EVENTS", "GDELT_AVG_TONE",
]  # fmt: skip


async def gather(session: AsyncSession, cfg: AppConfig, t: datetime) -> tuple[dict, float | None, dict]:
    """Observations per bias input at ``t``, the S&P futures change (risk-off rule), and GDELT values."""
    tz = ZoneInfo(cfg.timezone)
    today = t.astimezone(tz).date()
    day_start = datetime.combine(today, datetime.min.time(), tz)
    m = await repo.latest_macro(session, MACRO, t)
    obs: dict[str, Observation | None] = {}

    def chg(name: str) -> Observation | None:
        r = m.get(name)
        if r is None or r.change_pct is None:
            return None
        return Observation(r.change_pct, r.ts, r.source)

    fut = [o for o in (chg("SP500_FUT"), chg("NASDAQ_FUT")) if o is not None]
    obs["us_futures"] = (
        Observation(sum(o.value for o in fut) / len(fut), min(o.at for o in fut), "yahoo",
                    {"parts": {"sp500": fut[0].value, **({"nasdaq": fut[1].value} if len(fut) > 1 else {})}})
        if fut else None
    )  # fmt: skip
    spx = chg("SP500_FUT")

    # GIFT Nifty premium over the last Nifty close (Kite daily candle, else Yahoo ^NSEI)
    gift = m.get("GIFT_NIFTY")
    base, base_src = None, None
    closes = await market_repo.prev_daily_close(session, ["NIFTY"], day_start)
    if "NIFTY" in closes:
        base, base_src = closes["NIFTY"], "kite"
    elif (n := m.get("NIFTY_SPOT")) is not None:
        same_day = n.ts.astimezone(tz).date() == today
        prev = (n.meta or {}).get("prev_close")
        base, base_src = (prev if same_day else n.value), "yahoo"
    obs["gift_premium"] = (
        Observation((gift.value / base - 1) * 100, gift.ts, "nse_gift_nifty",
                    {"gift": gift.value, "nifty_close": base, "nifty_source": base_src})
        if gift is not None and base else None
    )  # fmt: skip

    # India VIX change: Kite 5-minute candles vs the previous close, else Yahoo
    vix = None
    bars = await market_repo.candles_as_of(
        session, "INDIAVIX", "5m", t, 1, cfg.market_data.candle_available_delay_s
    )
    vclose = await market_repo.prev_daily_close(session, ["INDIAVIX"], day_start)
    if bars and bars[-1].ts >= day_start and "INDIAVIX" in vclose:
        vix = Observation((bars[-1].c / vclose["INDIAVIX"] - 1) * 100, bars[-1].ts, "kite",
                          {"level": bars[-1].c})  # fmt: skip
    elif (o := chg("INDIAVIX")) is not None:
        vix = Observation(o.value, o.at, o.source, {"level": m["INDIAVIX"].value})
    obs["india_vix"] = vix
    obs["usd_inr"] = chg("USDINR")
    obs["brent"] = chg("BRENT")
    fii = m.get("FII_NET_CR")
    obs["fii_flow"] = Observation(fii.value, fii.ts, fii.source) if fii else None
    gdelt = {k.removeprefix("GDELT_").lower(): r.value for k, r in m.items() if k.startswith("GDELT_")}
    return obs, (spx.value if spx else None), gdelt


def _geo_seen(r: MarketBias) -> tuple[bool, bool]:
    """(graded major, flag in force) of an earlier run; runs before the hysteresis carry no ``confirmed``."""
    g = r.geo or {}
    return g.get("severity") == "major", bool(g.get("confirmed", GEO_REASON in (r.risk_off_reasons or [])))


async def run_bias(
    sessions: async_sessionmaker[AsyncSession],
    cfg: AppConfig,
    config_version: str,
    llm: LlmClient | None,
    t: datetime,
    trigger: str,
) -> MarketBias:
    ga = cfg.global_analyst
    tz = ZoneInfo(cfg.timezone)
    async with sessions() as s:
        obs, spx, gdelt = await gather(s, cfg, t)
        heads = await repo.macro_headlines(s, t - timedelta(hours=ga.geo_lookback_h), t, ga.geo_max_clusters)
        prior = await repo.geo_history(s, t, t - timedelta(hours=ga.geo_lookback_h), ga.geo_confirm_runs)

    geo, geo_available = None, False
    if not heads:
        geo, geo_available = (
            {"severity": "none", "event": "", "cluster_ids": [], "note": "no macro news"},
            True,
        )
    elif llm is not None and llm.enabled:
        res, flag = await flag_geo_risk(
            llm, as_of=t, gdelt=gdelt,
            headlines=[Headline(cid, ts, pub, h) for cid, ts, pub, h in heads],
        )  # fmt: skip
        if flag is not None:
            geo, geo_available = flag.model_dump() | {"model": res.model, "reused": res.reused}, True
        else:
            geo = {"status": res.status, "error": res.error}
    graded = (geo or {}).get("severity") == "major" if geo_available else None
    flagged = geo_flag(graded, [_geo_seen(r) for r in prior], ga.geo_confirm_runs)
    if geo is not None:
        geo = geo | {"confirmed": flagged}
    result = compute_bias(ga, obs, t, spx_change=spx, geo_major=flagged)
    async with sessions.begin() as s:
        row = await repo.add_bias(
            s,
            ts=t,
            trading_day=t.astimezone(tz).date(),
            trigger=trigger,
            score=result.score,
            label=result.label,
            risk_off=result.risk_off,
            risk_off_reasons=result.risk_off_reasons,
            inputs=result.inputs,
            missing=result.missing,
            geo=geo,
            geo_available=geo_available,
            config_version=config_version,
        )
    log.info("market bias", extra={"label": result.label, "score": result.score, "trigger": trigger,
                                   "missing": result.missing, "geo_available": geo_available})  # fmt: skip
    return row
