"""Results XBRL (HLD §5.3.1): NSE's integrated filing list and files parsed, figures summarized.

The XBRL below has the shape of NSE's integrated filing files (checked against RELIANCE and HDFCBANK for the
September 2026 quarter): the quarter in context ``OneD``, the year to date in ``FourD``, segment values in
contexts with a scenario, values in rupees.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pytest

from app.core.clock import IST
from app.ingest.results_xbrl import XbrlError, comparisons, parse_listing, parse_xbrl
from app.research.xbrl import crore, fiscal_label, summarize

NS = 'xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt"'


def _ctx(cid: str, start: str, end: str, scenario: bool = False) -> str:
    sc = "<xbrli:scenario><x>seg</x></xbrli:scenario>" if scenario else ""
    return (f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="s">1</xbrli:identifier>'
            f"</xbrli:entity><xbrli:period><xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}"
            f"</xbrli:endDate></xbrli:period>{sc}</xbrli:context>")  # fmt: skip


def xbrl(values: dict[str, float], start: str = "2026-07-01", end: str = "2026-09-30") -> bytes:
    facts = "".join(
        f'<in-capmkt:{k} contextRef="OneD" unitRef="INR" decimals="-5">{v}</in-capmkt:{k}>'
        for k, v in values.items()
    )
    rev = "in-capmkt:RevenueFromOperations"
    parts = [
        f'<?xml version="1.0" encoding="UTF-8"?><xbrli:xbrl {NS}>',
        _ctx("FourD", "2026-04-01", end),
        _ctx("SegD", start, end, scenario=True),
        _ctx("OneD", start, end),
        '<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>',
        f'<{rev} contextRef="SegD" unitRef="INR">1</{rev}>',  # a segment value: ignored
        f'<{rev} contextRef="FourD" unitRef="INR">9</{rev}>',  # year to date: ignored
        facts,
        '<in-capmkt:NameOfTheCompany contextRef="OneD">Test Ltd</in-capmkt:NameOfTheCompany></xbrli:xbrl>',
    ]
    return "".join(parts).encode()


CR = 1e7
IND_AS = {
    "RevenueFromOperations": 1000 * CR,
    "OtherIncome": 20 * CR,
    "FinanceCosts": 10 * CR,
    "DepreciationDepletionAndAmortisationExpense": 30 * CR,
    "ProfitBeforeExceptionalItemsAndTax": 150 * CR,
    "ExceptionalItemsBeforeTax": -5 * CR,
    "ProfitBeforeTax": 145 * CR,
    "ProfitLossForPeriod": 110 * CR,
    "ProfitOrLossAttributableToOwnersOfParent": 100 * CR,
    "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations": 12.5,
}
BANK = {
    "Income": 1200 * CR,
    "InterestEarned": 900 * CR,
    "InterestExpended": 500 * CR,
    "OtherIncome": 300 * CR,
    "OperatingProfitBeforeProvisionAndContingencies": 350 * CR,
    "ProvisionsOtherThanTaxAndContingencies": 40 * CR,
    "ProfitLossForThePeriod": 230 * CR,
}


def test_parse_xbrl_reads_the_quarter_only():
    p = parse_xbrl(xbrl(IND_AS))
    assert (p.start, p.end, p.format) == (date(2026, 7, 1), date(2026, 9, 30), "ind-as")
    assert p.values["revenue"] == 1000 * CR  # not the segment (scenario) or year-to-date value
    assert p.values["profit_owners"] == 100 * CR and p.values["eps_diluted"] == 12.5
    bank = parse_xbrl(xbrl(BANK))
    assert (
        bank.format == "bank" and bank.values["interest_earned"] == 900 * CR and "revenue" not in bank.values
    )
    with pytest.raises(XbrlError, match="DOCTYPE"):
        parse_xbrl(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>')
    with pytest.raises(XbrlError, match="limit"):
        parse_xbrl(xbrl(IND_AS), max_bytes=100)
    with pytest.raises(XbrlError, match="three-month"):
        parse_xbrl(xbrl(IND_AS, start="2026-04-01"))  # only a half year
    with pytest.raises(XbrlError, match="not valid XML"):
        parse_xbrl(b"<x>")


LISTING = {"data": [
    {"symbol": "RELIANCE", "qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "audited": "Un-Audited",
     "broadcast_Date": "30-Oct-2026 21:32:55", "type_Sub": "Original", "seq_Id": "207709",
     "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/A.xml"},
    {"symbol": "RELIANCE", "qe_Date": "30-SEP-2026", "consolidated": "Standalone", "audited": "Un-Audited",
     "broadcast_Date": None, "revised_Date": "02-Nov-2026 10:00:00", "type_Sub": "Revision", "seq_Id": "1",
     "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/B.xml"},
    {"symbol": "RELIANCE", "qe_Date": "30-JUN-2026", "consolidated": "Consolidated", "audited": "Un-Audited",
     "broadcast_Date": "17-Jul-2026 19:50:03", "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/C.xml"},
    {"symbol": "RELIANCE", "qe_Date": "30-SEP-2025", "consolidated": "Consolidated", "audited": "Audited",
     "broadcast_Date": "17-Oct-2025 19:50:03", "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/D.xml"},
    {"symbol": "RELIANCE", "qe_Date": "30-SEP-2025", "consolidated": "Consolidated", "audited": "Audited",
     "broadcast_Date": "20-Oct-2025 10:00:00", "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/E.xml"},
    {"symbol": "RELIANCE", "qe_Date": "30-SEP-2026", "consolidated": "Consolidated",
     "broadcast_Date": "30-Oct-2026 21:32:55", "xbrl": "https://nsearchives.nseindia.in/corporate/xbrl/-"},
]}  # fmt: skip


def test_listing_and_comparisons():
    rows = parse_listing(LISTING)
    assert [r.xbrl[-5:] for r in rows] == ["A.xml", "B.xml", "C.xml", "D.xml", "E.xml"]  # no file: skipped
    a, b = rows[0], rows[1]
    assert a.filed_at == datetime(2026, 10, 30, 21, 32, 55, tzinfo=IST) and a.basis == "consolidated"
    assert not a.audited and not a.revision
    assert b.basis == "standalone" and b.revision and b.filed_at == datetime(2026, 11, 2, 10, 0, tzinfo=IST)
    assert rows[3].audited
    # year ago (the later of two filings) and the previous quarter, consolidated only
    assert [c.xbrl[-5:] for c in comparisons(rows, a)] == ["E.xml", "C.xml"]
    assert comparisons(rows, b) == []


@dataclass
class Row:
    symbol: str
    period_end: date
    basis: str
    format: str
    values: dict
    filed_at: datetime
    available_at: datetime


def _row(end: date, values: dict, basis: str = "consolidated", fmt: str = "ind-as") -> Row:
    filed = datetime.combine(end + timedelta(days=30), datetime.min.time(), IST)
    return Row("TEST", end, basis, fmt, parse_xbrl(xbrl(values)).values, filed, filed)


def test_summary_against_a_year_ago_and_the_previous_quarter():
    q = date(2026, 9, 30)
    ya = {**IND_AS, "RevenueFromOperations": 800 * CR, "ProfitOrLossAttributableToOwnersOfParent": -20 * CR}
    pq = {**IND_AS, "RevenueFromOperations": 1000 * CR}
    rows = [_row(q - timedelta(days=365), ya), _row(q - timedelta(days=92), pq), _row(q, IND_AS),
            _row(q, {**IND_AS, "RevenueFromOperations": 1 * CR}, basis="standalone")]  # fmt: skip
    s = summarize(rows, rows[2].filed_at + timedelta(hours=1))
    assert s["quarter"] == "Q2 FY27" and s["basis"] == "consolidated"
    rev = s["lines"]["revenue"]
    assert rev["value"] == 1000 * CR and rev["yoy_pct"] == 25.0 and rev["qoq_pct"] == 0.0
    # EBITDA = 150 + 10 + 30 - 20 = 170 crore, margin 17%
    assert s["lines"]["ebitda"]["value"] == 170 * CR and s["lines"]["ebitda"]["margin_pct"] == 17.0
    lines = s["text"].splitlines()
    assert lines[1] == (
        "- Revenue from operations Rs 1,000 crore in Q2 FY27, up 25% on the year (from Rs 800 crore), "
        "flat on the quarter."
    )
    assert "turned to a profit from a loss of Rs 20.00 crore on the year" in lines[3]
    assert lines[-1] == "- Includes an exceptional charge of Rs 5.00 crore in Q2 FY27."
    assert all(f["source"] == "xbrl" for f in s["facts"]) and s["facts"][0]["material"]
    # news a day after a later filing: nothing new for it
    assert summarize(rows, rows[2].filed_at + timedelta(days=3)) is None


def test_bank_summary_and_formatting():
    q = date(2026, 9, 30)
    s = summarize([_row(q, BANK, fmt="bank")], datetime(2026, 10, 30, tzinfo=IST))
    assert list(s["lines"]) == ["revenue", "nii", "ppop", "provisions", "net_profit"]
    assert s["lines"]["nii"]["value"] == 400 * CR
    assert s["text"].splitlines()[1].startswith("- Total income Rs 1,200 crore in Q2 FY27")
    assert s["text"].splitlines()[-1] == "- No year-earlier quarter on file."
    assert crore(3328610000000) == "3,32,861" and crore(-8.37e9) == "-837" and crore(5e7) == "5.00"
    assert crore(12345678 * CR) == "1,23,45,678"
    assert fiscal_label(date(2027, 3, 31)) == "Q4 FY27" and fiscal_label(date(2026, 6, 30)) == "Q1 FY27"
