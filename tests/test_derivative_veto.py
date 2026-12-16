"""Veto 9, derivative OI (Spec v2 §10; HLD §5.5, §11): futures OI, the stock's option chain, FII positioning.

Pure tests on the veto, plus the two point-in-time queries on the local Postgres (made-up symbol, 2001)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from sqlalchemy import delete, insert

from app.db.models import OiSnapshot
from app.db.repos import market as market_repo
from app.strategy.engine import conviction_for
from app.strategy.vetoes import FiiPositioning, OptionFlow, fii_positioning, v9_derivative
from tests.test_gatekeeper_db import sessions  # noqa: F401 (fixture)
from tests.test_strategy import IST, T, cfg, market, tech, ticker  # noqa: F401 (fixture)

BEARISH_WRITING = OptionFlow(T, call_chg=90_000, put_chg=5_000, call_oi=600_000, put_oi=500_000)  # tilt -0.89
BULLISH_WRITING = OptionFlow(T, call_chg=-4_000, put_chg=80_000, call_oi=600_000, put_oi=500_000)


def v9(cfg, direction=1, oi_state="long_buildup", options=None, fii=None):  # noqa: F811
    k = ticker(cfg, direction=direction, tech=tech(oi_state=oi_state), options=options)
    return v9_derivative(market(fii=fii), k, cfg.vetoes, cfg.strategy, IST)


def test_option_flow_numbers():
    assert round(BEARISH_WRITING.tilt, 2) == -0.89 and round(BEARISH_WRITING.activity, 3) == 0.086
    assert OptionFlow(T, 0, 0, 10, 10).tilt is None and OptionFlow(T, 5, 5, 0, 0).activity == 0.0


def test_futures_against_reject_as_in_spec(cfg):  # noqa: F811
    r = v9(cfg, oi_state="short_buildup", options=BULLISH_WRITING)
    assert (r.action, r.reason) == ("reject", "futures show short buildup")
    assert v9(cfg, direction=-1, oi_state="long_buildup").action == "reject"


def test_option_writers_against(cfg):  # noqa: F811
    # futures neither for nor against: the option chain decides
    r = v9(cfg, oi_state=None, options=BEARISH_WRITING)
    assert r.action == "reject" and "calls written (-0.89, 9% of near OI)" in r.reason
    r = v9(cfg, oi_state="long_unwinding", options=BEARISH_WRITING)
    assert r.action == "reject" and r.reason.endswith("futures long unwinding")
    # futures confirm the Long: one step lower, not a reject
    r = v9(cfg, oi_state="short_covering", options=BEARISH_WRITING)
    assert r.action == "modify" and "futures confirm (short covering)" in r.reason
    assert r.values["oc_tilt"] == -0.895 and r.values["oc_call_chg"] == 90_000
    # writers on the trade's side, or too little activity: pass
    assert v9(cfg, oi_state=None, options=BULLISH_WRITING).action == "pass"
    quiet = replace(BEARISH_WRITING, call_oi=6_000_000, put_oi=5_000_000)  # 0.9% of the strikes' OI
    assert v9(cfg, oi_state=None, options=quiet).action == "pass"
    # Short is the mirror: put writing is against it
    r = v9(cfg, direction=-1, oi_state="short_buildup", options=BULLISH_WRITING)
    assert r.action == "modify" and "puts written" in r.reason
    assert v9(cfg, direction=-1, oi_state=None, options=BULLISH_WRITING).action == "reject"
    assert v9(cfg, direction=-1, oi_state=None, options=BEARISH_WRITING).action == "pass"


def test_no_option_chain_falls_back_to_futures(cfg):  # noqa: F811
    r = v9(cfg, oi_state="long_buildup", options=None)
    assert r.action == "pass" and r.reason == "no fresh option chain: futures OI only"
    assert v9(cfg, oi_state=None).reason == "no futures OI change; no fresh option chain: futures OI only"


def test_fii_positioning(cfg):  # noqa: F811
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(61)]
    hist = [(d, 0.20 + 0.001 * i) for i, d in enumerate(days[:-1])] + [(days[-1], 0.15)]
    f = fii_positioning(hist)
    assert f is not None and f.day == days[-1] and f.long_share == 0.15 and f.pct_rank == 0.0
    assert fii_positioning(hist[:15]) is None  # too little history to rank
    assert fii_positioning(hist[:-1] + [(days[-1], 0.5)]).pct_rank == 100.0

    short_fii = FiiPositioning(days[-1], 0.15, 3.0)
    r = v9(cfg, fii=short_fii)
    assert r.action == "modify" and "FIIs unusually short in index futures (15% long, 3th pct" in r.reason
    assert v9(cfg, direction=-1, oi_state="short_buildup", fii=short_fii).action == "pass"
    long_fii = FiiPositioning(days[-1], 0.6, 95.0)
    assert v9(cfg, direction=-1, oi_state="short_buildup", fii=long_fii).action == "modify"
    assert v9(cfg, fii=FiiPositioning(days[-1], 0.2, 50.0)).action == "pass"
    # both: one modify, both reasons
    r = v9(cfg, oi_state="short_covering", options=BEARISH_WRITING, fii=short_fii)
    assert r.action == "modify" and "option writers" in r.reason and "FIIs" in r.reason


def test_modify_lowers_conviction_one_step(cfg):  # noqa: F811
    kw = dict(bias_label="bullish", direction=1, clean=True, late=False, bias_conflict=False, grade="A")
    sc = cfg.strategy
    assert conviction_for(0.9, sc, **kw) == "High"
    assert conviction_for(0.9, sc, **kw, derivative_conflict=True) == "Medium"
    assert conviction_for(sc.medium_at + 0.01, sc, **kw, derivative_conflict=True) == "Low"


async def test_option_flow_and_fii_queries(sessions):  # noqa: F811
    t = datetime(2001, 3, 6, 11, 0, tzinfo=IST)
    exp = date(2001, 3, 29)
    rows = []
    snaps = [
        (t - timedelta(minutes=20), t - timedelta(minutes=19)),
        (t - timedelta(minutes=2), t + timedelta(minutes=1)),
    ]
    for ts, fetched in snaps:
        for i, strike in enumerate((90.0, 95.0, 100.0, 105.0, 110.0)):
            rows.append(dict(symbol="ZZOPT", expiry=exp, strike=strike, ts=ts, underlying_value=101.0,
                             ce_oi=1000, ce_chg_oi=100 * (i + 1), pe_oi=1000, pe_chg_oi=10,
                             fetched_at=fetched, source="nse"))  # fmt: skip
    far = dict(rows[0], expiry=date(2001, 4, 26), ce_chg_oi=99_999)  # a later expiry is ignored
    async with sessions.begin() as s:
        await s.execute(delete(OiSnapshot).where(OiSnapshot.symbol == "ZZOPT"))
        await s.execute(insert(OiSnapshot), rows + [far])
    try:
        async with sessions() as s:
            flows = await market_repo.option_flow_as_of(s, ["ZZOPT", "NONE"], t, timedelta(minutes=45), 3)
            stale = await market_repo.option_flow_as_of(s, ["ZZOPT"], t, timedelta(minutes=10), 3)
        # the 10:58 snapshot was fetched after 11:00: the 10:40 one is used; strikes 100, 105, 95
        ts, dce, dpe, ce, pe = flows["ZZOPT"]
        assert ts == t - timedelta(minutes=20) and (dce, dpe, ce, pe) == (300 + 400 + 200, 30, 3000, 3000)
        assert "NONE" not in flows and stale == {}

        async with sessions() as s:
            hist = await market_repo.fii_index_long_share(s, date(2026, 12, 17), 61)
        assert len(hist) <= 61 and all(a[0] < b[0] for a, b in zip(hist, hist[1:], strict=False))
        assert all(d < date(2026, 12, 17) and 0 <= x <= 1 for d, x in hist)
    finally:
        async with sessions.begin() as s:
            await s.execute(delete(OiSnapshot).where(OiSnapshot.symbol == "ZZOPT"))
