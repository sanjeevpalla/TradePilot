"""Milestone 3 parsers (real NSE / NSDL / Yahoo / FRED / GDELT / MoSPI payloads) and the dataset scheduler."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.core.clock import IST, SimClock
from app.core.config import DatasetConfig, Settings
from app.ingest import exchange_data as ex
from app.ingest import macro
from app.ingest.calendar import TradingCalendar
from app.ingest.extra_sources import parse_finnhub_news, parse_large_deals, parse_mospi_calendar
from app.ingest.health import HealthTracker
from app.ingest.jobs import DatasetLoop, JobContext, NotPublishedYet, published_at
from app.ingest.option_chain import parse_expiries, parse_option_chain
from tests.conftest import FETCHED_AT, FIXTURES


def _text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8", errors="replace")


def _json(name: str):
    return json.loads((FIXTURES / name).read_bytes())


# -- exchange data -----------------------------------------------------------------------------------
def test_fo_ban():
    day, symbols = ex.parse_fo_ban(_text("nse_fo_secban.csv"))
    assert day == date(2026, 12, 14)
    assert symbols[:2] == ["AMBUJACEM", "APLAPOLLO"] and len(symbols) == 5


def test_mwpl():
    rows = ex.parse_combineoi((FIXTURES / "nse_combineoi.zip").read_bytes())
    amb = next(r for r in rows if r["symbol"] == "AMBUJACEM")
    assert amb["date"] == date(2026, 12, 11) and amb["mwpl"] == 102300439
    assert amb["mwpl_pct"] == pytest.approx(92.8, abs=0.1)
    assert amb["limit_next_day"] == "No Fresh Positions"


def test_surveillance():
    asm = ex.parse_asm(_json("nse_asm.json"))
    assert {r["list"] for r in asm} == {"ASM-LT", "ASM-ST"}
    assert asm[0]["stage"] == "ASM-LT Stage I" and asm[0]["date"] == date(2026, 12, 11)
    gsm = ex.parse_gsm(_json("nse_gsm.json"))
    assert gsm and all(r["list"] == "GSM" for r in gsm)
    assert gsm[0]["symbol"] == "AGSTRA" and gsm[0]["stage"] == "IBC - Receipt & GSM 0"


def test_event_calendar():
    rows = ex.parse_event_calendar(_json("nse_event_calendar.json"))
    assert rows[0]["symbol"] == "GLOBAL" and rows[0]["event_date"] == date(2026, 12, 14)
    assert ex.event_type("Financial Results/Other business matters") == "results"
    assert ex.event_type("Fund Raising") == "fund_raising"
    assert ex.event_type("Stock Split/Other business matters") == "split_bonus"


@pytest.mark.parametrize(
    "subject,kind,ratio,amount,factor",
    [
        (
            "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share",
            "split",
            "10:2",
            None,
            5,
        ),
        (
            "Face Value Split (Sub-Division) - From Rs 5 /- Per Share To Re 1/- Per Share",
            "split",
            "5:1",
            None,
            5,
        ),
        ("Bonus 1:1", "bonus", "1:1", None, 2),
        ("Bonus 1:2", "bonus", "1:2", None, 1.5),
        ("Interim Dividend - Rs 1.25 Per Share", "dividend", None, 1.25, None),
        ("Final Dividend - Rs 2 Per Share / Special Dividend - Re 1 Per Share", "dividend", None, 3, None),
        ("Rights 1:5 @ Premium Rs 100/-", "rights", "1:5", None, None),
        ("Buy Back", "buyback", None, None, None),
        ("Interest Payment", "other", None, None, None),
    ],
)
def test_corporate_action_subjects(subject, kind, ratio, amount, factor):
    a = ex.parse_action(subject)
    assert (a["action_type"], a["ratio"], a["amount"], a["adjustment_factor"]) == (
        kind,
        ratio,
        amount,
        factor,
    )


def test_corp_actions_payload():
    rows = ex.parse_corp_actions(_json("nse_corp_actions.json"))
    split = next(r for r in rows if r["action_type"] == "split")
    assert split["ex_date"] is not None and split["adjustment_factor"] == 5


def test_index_constituents_and_sectors():
    it = ex.parse_index_csv(_text("nse_ind_niftyit.csv"))
    assert ("COFORGE", "Information Technology") in it
    sectors = ex.sectors_from_constituents(
        {"NIFTY500": [("SBIN", "Financial Services"), ("INFY", "Information Technology")]},
        {"BANKNIFTY": [("SBIN", None)], "NIFTYPSUBANK": [("SBIN", None)], "NIFTYIT": [("INFY", None)]},
        ["NIFTYPSUBANK", "BANKNIFTY", "NIFTYIT"],
    )
    assert sectors["SBIN"] == ("Financial Services", "NIFTYPSUBANK")  # priority order wins
    assert sectors["INFY"] == ("Information Technology", "NIFTYIT")


def test_bhavcopy_with_delivery():
    rows = ex.parse_sec_bhavdata(_text("nse_sec_bhavdata_full.csv"))
    r = next(r for r in rows if r["symbol"] == "20MICRONS")
    assert r["date"] == date(2026, 12, 11) and r["series"] == "EQ"
    assert (r["close"], r["volume"], r["deliv_qty"], r["deliv_pct"]) == (172.71, 28001, 15726, 56.16)
    be = next(r for r in rows if r["symbol"] == "21STCENMGM")
    assert be["deliv_qty"] is None and be["deliv_pct"] is None  # "-" in the file


def test_fo_bhavcopy_futures_and_option_sums():
    rows = ex.parse_fo_bhavcopy((FIXTURES / "nse_fo_bhavcopy.csv.zip").read_bytes())
    futs = [r for r in rows if r["instrument"] in ("FUTSTK", "FUTIDX")]
    opts = [r for r in rows if r["instrument"] in ("OPTSTK", "OPTIDX")]
    assert futs and opts
    o = opts[0]
    assert o["oi"] == o["ce_oi"] + o["pe_oi"] and o["volume"] == o["ce_volume"] + o["pe_volume"]
    assert {r["symbol"] for r in rows} <= {"RELIANCE", "NIFTY"}


def test_participant_oi():
    rows = ex.parse_participant_oi(_text("nse_participant_oi.csv"), date(2026, 12, 11))
    fii = {r["segment"]: r for r in rows if r["participant"] == "FII"}
    assert fii["future_index"]["long_contracts"] == 48515 and fii["future_index"]["short_contracts"] == 131265
    assert fii["total"]["long_contracts"] == 5770940
    assert {r["participant"] for r in rows} == {"CLIENT", "DII", "FII", "PRO", "TOTAL"}


def test_fii_dii_and_gift_nifty():
    rows = {r["instrument"]: r for r in ex.parse_fii_dii(_json("nse_fiidii.json"), "nse_fii_dii")}
    assert rows["FII_NET_CR"]["value"] == -444.45 and rows["DII_NET_CR"]["value"] == 1272.32
    assert rows["FII_NET_CR"]["ts"] == datetime(2026, 12, 11, tzinfo=IST)
    (g,) = ex.parse_gift_nifty(_json("nse_marketstatus.json"), "nse_gift_nifty")
    assert g["value"] == 26087 and g["change_pct"] == 0.33
    assert g["ts"] == datetime(2026, 12, 12, 2, 44, tzinfo=IST)


def test_option_chain():
    assert parse_expiries(_json("nse_option_contract_info.json"))[0] == date(2026, 12, 15)
    rows = parse_option_chain(_json("nse_option_chain_v3.json"), "NIFTY")
    assert len(rows) == 6
    r = next(r for r in rows if r["strike"] == 25800)
    assert r["ts"] == datetime(2026, 12, 11, 15, 45, tzinfo=IST)
    assert (r["ce_oi"], r["pe_oi"], r["ce_iv"]) == (79838, 134175, 13.22)
    assert r["underlying_value"] == 25921.8 and r["expiry"] == date(2026, 12, 15)


# -- macro -------------------------------------------------------------------------------------------
def test_yahoo_chart():
    (r,) = macro.parse_yahoo_chart(_json("yahoo_chart_es.json"), "SP500_FUT", "yahoo_quotes")
    assert r["value"] == 7068.75 and r["change_pct"] == pytest.approx((7068.75 / 7053 - 1) * 100, abs=1e-4)
    assert r["ts"].tzinfo is not None
    (adr,) = macro.parse_yahoo_chart(_json("yahoo_chart_infy.json"), "ADR_INFY", "yahoo_quotes")
    assert adr["meta"]["symbol"] == "INFY"


def test_fred_json():
    # Shape of api.stlouisfed.org/fred/series/observations?file_type=json (documented; values as strings).
    obs = [
        {"realtime_start": "2026-12-19", "realtime_end": "2026-12-19", "date": d, "value": v}
        for d, v in [("2026-12-10", "4.93"), ("2026-12-08", "4.90"), ("2026-12-09", ".")]
    ]
    rows = macro.parse_fred_json({"observations": obs}, "US10Y", "fred")
    assert [r["value"] for r in rows] == [4.90, 4.93]  # sorted by date; "." (holiday) skipped
    assert rows[-1]["ts"] == datetime(2026, 12, 10, tzinfo=UTC)
    assert rows[0]["change_pct"] is None
    assert rows[1]["change_pct"] == pytest.approx((4.93 / 4.90 - 1) * 100, abs=1e-4)
    assert macro.parse_fred_json({}, "US10Y", "fred") == []


def test_eia_documented_shape():
    # Shape from EIA API v2 documentation (no live sample: needs an API key).
    data = {
        "response": {
            "data": [
                {"period": "2026-12-04", "value": "420100", "units": "MBBL"},
                {"period": "2026-11-27", "value": "421000", "units": "MBBL"},
            ]
        }
    }
    rows = macro.parse_eia(data, "EIA_US_CRUDE_STOCKS", "eia")
    assert [r["value"] for r in rows] == [421000, 420100]
    assert rows[1]["change_pct"] == pytest.approx((420100 / 421000 - 1) * 100, abs=1e-4)


def test_nsdl_fpi():
    rows = {r["instrument"]: r for r in macro.parse_nsdl_fpi(_text("nsdl_fpi_latest.html"), "nsdl_fpi")}
    assert rows["FPI_EQUITY_NET_CR"]["value"] == 6987.0
    assert rows["FPI_DEBT_VRR_NET_CR"]["value"] == -2.97  # "(2.97)" is negative
    assert rows["FPI_TOTAL_NET_CR"]["value"] == 7367.5
    assert rows["FPI_TOTAL_NET_CR"]["ts"] == datetime(2026, 12, 11, tzinfo=IST)


def test_gdelt():
    url = macro.parse_gdelt_lastupdate(_text("gdelt_lastupdate.txt"))
    assert url and macro.gdelt_stamp(url) == "20261212160000"
    rows = {
        r["instrument"]: r
        for r in macro.summarize_gdelt(
            (FIXTURES / "gdelt_export.CSV.zip").read_bytes(), "20261212160000", "gdelt", -9.0, 5
        )
    }
    assert rows["GDELT_CONFLICT_EVENTS"]["value"] == 15  # fixture keeps 15 QuadClass-4 events
    assert rows["GDELT_CONFLICT_EVENTS"]["meta"]["events"] == 25
    assert len(rows["GDELT_CONFLICT_EVENTS"]["meta"]["top_severe"]) <= 5
    assert rows["GDELT_CONFLICT_EVENTS"]["ts"] == datetime(2026, 12, 12, 16, tzinfo=UTC)


# -- news-like sources -------------------------------------------------------------------------------
def test_large_deals(cfg):
    items = parse_large_deals(
        _json("nse_largedeal.json"), source="nse_deals", cfg=cfg.sources["nse_deals"], fetched_at=FETCHED_AT
    )
    bulk = next(i for i in items if i.source_category == "Bulk deal")
    assert bulk.symbol == "AFIL" and "bought 6,928,762 shares" in bulk.headline and "Rs 9.63" in bulk.headline
    assert bulk.ts_quality == "inferred" and bulk.published_at == FETCHED_AT
    assert {i.source_category for i in items} == {"Bulk deal", "Block deal", "Short selling"}
    assert len({i.source_uid for i in items}) == len(items)


def test_finnhub_documented_shape(cfg):
    # Shape from Finnhub's /news documentation (no live sample: needs an API key).
    data = [
        {
            "category": "top news",
            "datetime": 1797000000,
            "headline": "Fed holds rates",
            "id": 7001,
            "related": "",
            "source": "Reuters",
            "summary": "s",
            "url": "https://x",
        }
    ]
    (item,) = parse_finnhub_news(
        data,
        source="finnhub_news",
        cfg=cfg.sources["finnhub_news"],
        fetched_at=FETCHED_AT,
        future_tolerance_s=120,
    )
    assert item.publisher == "Reuters" and item.ts_quality == "feed"
    assert item.published_at == datetime.fromtimestamp(1797000000, tz=UTC)


def test_mospi_calendar(cfg):
    (item,) = parse_mospi_calendar(
        _json("mospi_release_calendar.json"),
        source="mospi_calendar",
        cfg=cfg.sources["mospi_calendar"],
        fetched_at=FETCHED_AT,
    )
    assert item.headline.startswith("MoSPI advance release calendar updated: ARC 2026-27")
    assert item.url.startswith("https://www.mospi.gov.in/uploads/") and " " not in item.url


# -- scheduler ---------------------------------------------------------------------------------------
class FakeRedis:
    def __init__(self):
        self.kv: dict[str, str] = {}

    async def exists(self, *keys):
        return sum(k in self.kv for k in keys)

    async def set(self, key, value, ex=None):
        self.kv[key] = value

    async def hset(self, *a, **k):
        pass


def _ctx(cfg, redis, ds_cfg: DatasetConfig) -> JobContext:
    cal = TradingCalendar()
    cal.load([])
    return JobContext("ds", ds_cfg, cfg, Settings(), None, None, redis, cal)  # type: ignore[arg-type]


class Script:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def run(self, now):
        self.calls += 1
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


async def test_daily_slot_runs_once_and_retries(cfg):
    redis = FakeRedis()
    ds_cfg = DatasetConfig(kind="nse_mwpl", group="exchange", url="x", daily_at=["18:30"], retry_s=900)
    ctx = _ctx(cfg, redis, ds_cfg)
    clock = SimClock(datetime(2026, 12, 11, 18, 0, tzinfo=IST))  # a Friday
    ds = Script([NotPublishedYet("later"), 7])
    loop = DatasetLoop(ds, ctx, HealthTracker(None, 3), clock, asyncio.Event())

    await loop.step()
    assert ds.calls == 0  # before 18:30
    clock.set(datetime(2026, 12, 11, 18, 31, tzinfo=IST))
    await loop.step()
    assert ds.calls == 1 and not redis.kv  # not published: no marker
    clock.set(datetime(2026, 12, 11, 18, 40, tzinfo=IST))
    await loop.step()
    assert ds.calls == 1  # waiting for retry_s
    clock.set(datetime(2026, 12, 11, 18, 47, tzinfo=IST))
    await loop.step()
    assert ds.calls == 2 and "dataset:ds:2026-12-11:1830" in redis.kv
    clock.set(datetime(2026, 12, 11, 20, 0, tzinfo=IST))
    await loop.step()
    assert ds.calls == 2  # done for the day


async def test_trading_days_only_and_session_only(cfg):
    redis = FakeRedis()
    ds_cfg = DatasetConfig(
        kind="nse_bhavcopy", group="exchange", url="x", daily_at=["18:45"], trading_days_only=True
    )
    ds = Script([1])
    loop = DatasetLoop(
        ds,
        _ctx(cfg, redis, ds_cfg),
        HealthTracker(None, 3),
        SimClock(datetime(2026, 12, 12, 19, 0, tzinfo=IST)),
        asyncio.Event(),
    )  # Saturday
    await loop.step()
    assert ds.calls == 0

    oc = DatasetConfig(
        kind="nse_option_chain", group="derivatives", url="x", interval_s=180, in_session_only=True
    )
    clock = SimClock(datetime(2026, 12, 11, 9, 0, tzinfo=IST))
    ds2 = Script([5])
    loop2 = DatasetLoop(ds2, _ctx(cfg, redis, oc), HealthTracker(None, 3), clock, asyncio.Event())
    await loop2.step()
    assert ds2.calls == 0  # pre-open
    clock.set(datetime(2026, 12, 11, 9, 15, tzinfo=IST))
    assert await loop2.step() == 180 and ds2.calls == 1


def test_published_at_for_past_days(cfg):
    ds_cfg = DatasetConfig(kind="nse_bhavcopy", group="exchange", url="x", daily_at=["18:45"])
    ctx = _ctx(cfg, FakeRedis(), ds_cfg)
    now = datetime(2026, 12, 12, 10, 0, tzinfo=IST)
    assert published_at(ctx, date(2026, 12, 12), now) == now
    assert published_at(ctx, date(2026, 12, 10), now) == datetime.combine(
        date(2026, 12, 10), time(18, 45), IST
    )


def test_missing_days_skips_holidays_and_caps(cfg):
    ds_cfg = DatasetConfig(
        kind="nse_bhavcopy", group="exchange", url="x", daily_at=["18:45"], catchup_days=10
    )
    ctx = _ctx(cfg, FakeRedis(), ds_cfg)
    ctx.calendar.load([date(2026, 12, 9)])
    now = datetime(2026, 12, 11, 19, 0, tzinfo=IST)
    assert ctx.missing_days(now, date(2026, 12, 7)) == [
        date(2026, 12, 8),
        date(2026, 12, 10),
        date(2026, 12, 11),
    ]
    assert ctx.missing_days(now, date(2026, 12, 11)) == []
    assert ctx.missing_days(now, None)[0] >= now.date() - timedelta(days=10)


def test_dataset_config_needs_one_schedule():
    with pytest.raises(ValueError):
        DatasetConfig(kind="fred", group="macro", url="x")
    with pytest.raises(ValueError):
        DatasetConfig(kind="fred", group="macro", url="x", interval_s=60, daily_at=["06:00"])


def test_mwpl_before_future_equivalent_oi():
    """Files before about December 2025 have no future-equivalent OI: the ban limit was on open interest."""
    import io
    import zipfile

    text = (
        "Date, ISIN, Scrip Name, NSE Symbol, MWPL, Open Interest, Limit for Next Day\n"
        "18-DEC-2023,INE119A01028,BALRAMPUR CHINI MILLS LTD,BALRAMCHIN,23040698,24168000,No Fresh Positions\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("combineoi_18122023.csv", text)
    (row,) = ex.parse_combineoi(buf.getvalue())
    assert row["date"] == date(2023, 12, 18) and row["fut_eq_oi"] == 24168000
    assert row["mwpl_pct"] == pytest.approx(104.89, abs=0.01)


def test_a_corrupt_archive_day_is_skipped(cfg, monkeypatch):
    """One damaged file on NSE's side (combineoi of 2025-06-30) must not stop the other days."""
    import contextlib
    import zipfile

    from app.ingest import jobs

    ds_cfg = DatasetConfig(kind="nse_mwpl", group="exchange", url="x", daily_at=["18:30"], catchup_days=10)
    ctx = _ctx(cfg, FakeRedis(), ds_cfg)

    @contextlib.asynccontextmanager
    async def session():
        yield None

    ctx.sessions = session  # type: ignore[assignment]

    async def last_date(s, model):
        return date(2026, 12, 7)

    monkeypatch.setattr(jobs.repo, "last_date", last_date)
    bad = date(2026, 12, 9)

    async def one(day, available):
        if day == bad:
            raise zipfile.BadZipFile("Bad magic number for file header")
        return 5

    now = datetime(2026, 12, 11, 19, 0, tzinfo=IST)
    assert asyncio.run(jobs.run_dated(ctx, now, object, one)) == 15  # 8th, 10th, 11th stored


def test_symbol_changes():
    data = (
        b"NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
        b"ICICI Life Insurance Limited,ICICIPRULI,ICICILIFE,23-OCT-2026\n"
        b"Zydus Lifesciences Limited,CADILAHC,ZYDUSLIFE,07-MAR-2022\n"
        b",780LTFL30,799LTFL30,19-FEB-2025\n"
        b"Broken row,,X,01-JAN-2020\n"
    )
    rows = ex.parse_symbol_changes(data)
    assert len(rows) == 3
    icici = next(r for r in rows if r["old_symbol"] == "ICICIPRULI")
    assert icici == {"old_symbol": "ICICIPRULI", "new_symbol": "ICICILIFE", "effective": date(2026, 10, 23),
                     "company": "ICICI Life Insurance Limited"}  # fmt: skip
    assert next(r for r in rows if r["old_symbol"] == "780LTFL30")["company"] is None
