"""Results XBRL against the local Postgres (HLD §5.3.1); NSE is a mock transport.

1. A stock with a results board meeting today is wanted; its filing list is read, the quarter's XBRL is
   stored (available from the fetch) with the year-ago and previous quarters (marked ts_assumed), and the
   stock is no longer wanted.
2. The Researcher puts the XBRL figures in a results cluster's facts and in front of the LLM, and the version
   is not available before the figures were.

Everything is dated 2001 so it never meets recorded data.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import delete, select

from app.core.clock import IST, SimClock
from app.db.models import CorporateEvent, FinancialResult
from app.db.repos import clusters as cluster_repo
from app.db.repos import results as repo
from app.ingest.http_policy import PoliteClient
from app.ingest.results_xbrl import check_symbol
from app.research.engine import Researcher
from tests.test_gatekeeper_db import T, raw, sessions  # noqa: F401 (fixture)
from tests.test_research_db import FakeFinBert, FakeLlm, cleanup, gatekeep
from tests.test_results_xbrl import CR, IND_AS, xbrl

SYM = "TEST_XB"
URL = "https://test.invalid/xbrl/"
FILED = T - timedelta(hours=2)  # 07:30 IST on the meeting day


def listing(sym: str, filed: datetime) -> dict:
    def r(end: str, f: datetime, name: str) -> dict:
        return {"symbol": sym, "qe_Date": end, "consolidated": "Consolidated", "audited": "Un-Audited",
                "broadcast_Date": f.astimezone(IST).strftime("%d-%b-%Y %H:%M:%S"), "type_Sub": "Original",
                "seq_Id": name, "xbrl": f"{URL}{sym}_{name}.xml"}  # fmt: skip

    return {"data": [
        r("31-DEC-2000", filed, "q3"),
        r("30-SEP-2000", filed - timedelta(days=90), "q2"),
        r("31-DEC-1999", filed - timedelta(days=365), "q3ya"),
        r("30-SEP-1999", filed - timedelta(days=455), "old"),
    ]}  # fmt: skip


FILES = {
    "q3": ("2000-10-01", "2000-12-31", IND_AS),
    "q2": ("2000-07-01", "2000-09-30", {**IND_AS, "RevenueFromOperations": 950 * CR}),
    "q3ya": ("1999-10-01", "1999-12-31", {**IND_AS, "RevenueFromOperations": 800 * CR}),
    "old": ("1999-07-01", "1999-09-30", IND_AS),
}


def transport(sym: str, hits: list[str]) -> httpx.MockTransport:
    def handle(req: httpx.Request) -> httpx.Response:
        hits.append(str(req.url))
        if req.url.path.endswith("integrated-filing-results"):
            assert req.url.params["symbol"] == sym
            return httpx.Response(200, content=json.dumps(listing(sym, FILED)).encode())
        name = req.url.path.rsplit("_", 1)[-1].removesuffix(".xml")
        start, end, values = FILES[name]
        return httpx.Response(200, content=xbrl(values, start, end))

    return httpx.MockTransport(handle)


async def _clean(sessions):  # noqa: F811
    """Only rows this test made: its own file URLs and its own symbol's events."""
    async with sessions.begin() as s:
        await s.execute(delete(FinancialResult).where(FinancialResult.xbrl_url.startswith(URL)))
        await s.execute(delete(CorporateEvent).where(CorporateEvent.symbol == SYM))


async def test_wanted_stock_is_fetched_with_its_comparisons(sessions, cfg):  # noqa: F811
    clock = SimClock(T + timedelta(minutes=10))
    hits: list[str] = []
    http = PoliteClient(cfg.http, clock, transport=transport(SYM, hits))
    day = T.astimezone(IST).date()
    await _clean(sessions)
    try:
        async with sessions.begin() as s:
            seen = T - timedelta(days=5)
            s.add(CorporateEvent(symbol=SYM, event_type="board_meeting", event_date=day, source="test",
                                 purpose="Financial Results", first_seen_at=seen))  # fmt: skip
        async with sessions() as s:
            want = await repo.results_wanted(s, clock.now(), clock.now() - timedelta(hours=48), day)
        anchor = datetime.combine(day, datetime.min.time(), clock.now().tzinfo)
        assert want == {SYM: anchor}

        assert await check_symbol(sessions, http, cfg.results_xbrl, clock, SYM, anchor) == 1
        async with sessions() as s:
            rows = {r.seq_id: r for r in (await s.scalars(
                select(FinancialResult).where(FinancialResult.symbol == SYM))).all()}  # fmt: skip
        assert set(rows) == {"q3", "q2", "q3ya"}  # not the older quarter
        q3 = rows["q3"]
        assert q3.period_end == date(2000, 12, 31) and q3.values["revenue"] == 1000 * CR
        assert not q3.ts_assumed and q3.available_at == clock.now() and q3.filed_at == FILED
        assert rows["q3ya"].ts_assumed and rows["q3ya"].available_at == rows["q3ya"].filed_at
        async with sessions() as s:
            assert await repo.results_wanted(s, clock.now(), clock.now() - timedelta(hours=48), day) == {}
            # point in time: before the fetch only the old quarters are known
            before = await repo.results_as_of(s, SYM, clock.now() - timedelta(minutes=1))
            assert [r.seq_id for r in before] == ["q3ya", "q2"]

        n = len(hits)
        assert await check_symbol(sessions, http, cfg.results_xbrl, clock, SYM, anchor) == 0
        assert len(hits) == n + 1  # the list again, no file fetched twice
    finally:
        await http.aclose()
        await _clean(sessions)


async def test_researcher_reads_the_xbrl_figures(sessions, cfg):  # noqa: F811
    prefix = f"test_xb{uuid.uuid4().hex[:8]}"
    clock = SimClock(T + timedelta(minutes=5))
    items = [raw(prefix, "json", "1", "Infosys Limited has submitted financial results", 0, st="filing",
                 publisher="NSE", symbol="INFY", category="Financial Results")]  # fmt: skip
    llm = FakeLlm({
        "results": {"directions": [{"symbol": "INFY", "direction": "positive"}], "magnitude": "standard",
                    "facts": [{"statement": "Revenue up 25% on the year", "material": True},
                              {"statement": "Margin 44% this quarter", "material": False}]},
    })  # fmt: skip
    hits: list[str] = []
    http = PoliteClient(cfg.http, clock, transport=transport("INFY", hits))
    await _clean(sessions)
    try:
        loaded, ids = await gatekeep(sessions, prefix, items, clock)
        cid = ids["INFY"]
        rs = Researcher(loaded.config, sessions, FakeFinBert(), llm, clock)
        first = await rs.assess(cid)  # no XBRL yet: the LLM reads the filing alone
        async with sessions() as s:
            v1 = await cluster_repo.latest_version(s, cid)
        assert v1.version == first and v1.event_type == "results" and "xbrl" not in v1.evidence

        # 30 minutes later the XBRL is fetched; the cluster is queued again
        clock.set(T + timedelta(minutes=35))
        anchor = T - timedelta(days=1)
        assert await check_symbol(sessions, http, cfg.results_xbrl, clock, "INFY", anchor) == 1
        async with sessions() as s:
            assert (await cluster_repo.get_cluster(s, cid)).research_pending
        clock.set(T + timedelta(minutes=40))
        await rs.assess(cid)
        async with sessions() as s:
            v2 = await cluster_repo.latest_version(s, cid)
        x = v2.evidence["xbrl"]["INFY"]
        assert x["quarter"] == "Q3 FY01" and x["lines"]["revenue"]["yoy_pct"] == 25.0
        assert v2.facts[0]["source"] == "xbrl" and v2.facts[0]["statement"].startswith(
            "Revenue from operations"
        )
        llm_facts = [f for f in v2.facts if f.get("source") != "xbrl"]
        assert [f["statement"] for f in llm_facts] == ["Revenue up 25% on the year"]  # 44% is in no source
        assert v2.facts_dropped == 1
        reports = llm.calls[-1][1]["reports"]
        assert reports[0]["publisher"] == "NSE results XBRL" and "up 25% on the year" in reports[0]["text"]
        # the catch-up rule would date it 15 s after the filing version; it waits for the XBRL instead
        assert v2.available_at >= T + timedelta(minutes=35)
    finally:
        await http.aclose()
        await cleanup(sessions, prefix)
        await _clean(sessions)
