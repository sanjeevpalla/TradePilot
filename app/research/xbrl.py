"""Results figures from the exchange XBRL (HLD §5.3.1): revenue, profit and margins are parsed, not read
by the LLM. Pure: stored filings in, the quarter's figures against a year earlier and the previous quarter
out, with the text the LLM is shown and the facts stored on the cluster version.

Lines (rupees, shown in crore): Ind-AS companies get revenue from operations, EBITDA (profit before
exceptional items and tax + finance costs + depreciation - other income, so other income does not pass as
operations) and its margin, net profit (owners of the parent when consolidated) and diluted EPS. Banks get
total income, net interest income, operating profit before provisions, provisions and net profit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol

CRORE = 1e7
NEAR_DAYS = 10
CURRENT_WITHIN = timedelta(days=1)  # a filing this long before the news counts as the news's quarter


class Filed(Protocol):
    symbol: str
    period_end: date
    basis: str
    format: str
    values: dict
    filed_at: datetime
    available_at: datetime


@dataclass(frozen=True)
class Line:
    key: str
    label: str
    material: bool = False
    margin_of: str | None = None  # a margin line: this line / revenue


IND_AS = (
    Line("revenue", "Revenue from operations", material=True),
    Line("ebitda", "EBITDA", margin_of="revenue"),
    Line("net_profit", "Net profit", material=True, margin_of="revenue"),
    Line("eps", "Diluted EPS"),
)
BANK = (
    Line("revenue", "Total income", material=True),
    Line("nii", "Net interest income", material=True),
    Line("ppop", "Operating profit before provisions"),
    Line("provisions", "Provisions"),
    Line("net_profit", "Net profit", material=True),
)


def fiscal_label(end: date) -> str:
    """Indian financial year, April to March: the quarter ending 2026-09-30 is Q2 FY27."""
    q = {6: 1, 9: 2, 12: 3, 3: 4}.get(end.month)
    fy = end.year + (1 if end.month > 3 else 0)
    return f"Q{q} FY{fy % 100:02d}" if q else end.strftime("%b %Y")


def derive(fmt: str, v: dict[str, float]) -> dict[str, float | None]:
    out: dict[str, float | None] = {
        "net_profit": v.get("profit_owners", v.get("profit")),
        "exceptional": v.get("exceptional"),
        "other_income": v.get("other_income"),
    }
    if fmt == "bank":
        out["revenue"] = v.get("total_income")
        ie, ix = v.get("interest_earned"), v.get("interest_expended")
        out["nii"] = ie - ix if ie is not None and ix is not None else None
        out["ppop"], out["provisions"] = v.get("ppop"), v.get("provisions")
        return out
    out["revenue"], out["eps"] = v.get("revenue"), v.get("eps_diluted")
    base = v.get("pbt_before_exceptional")
    if base is None and v.get("pbt") is not None:
        base = v["pbt"] - (v.get("exceptional") or 0.0)
    fc, dep = v.get("finance_costs"), v.get("depreciation")
    out["ebitda"] = (
        base + fc + dep - (v.get("other_income") or 0.0)
        if base is not None and fc is not None and dep is not None
        else None
    )
    return out


def pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return round(100.0 * (a - b) / abs(b), 1)


def margin(part: float | None, whole: float | None) -> float | None:
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, 1)


def crore(v: float) -> str:
    """Rupees as crore with Indian grouping: 3328610000000 -> "3,32,861"."""
    c = v / CRORE
    s = f"{abs(c):.0f}" if abs(c) >= 100 else f"{abs(c):.2f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([head, *groups, tail]) if head else ",".join([*groups, tail])
    return ("-" if c < 0 else "") + whole + (f".{frac}" if frac else "")


def _amount(key: str, v: float) -> str:
    return f"Rs {v:.2f}" if key == "eps" else f"Rs {crore(v)} crore"


def _change(key: str, now: float, before: float, when: str, show_from: bool) -> str | None:
    if before < 0 <= now:
        return f"turned to a profit from a loss of {_amount(key, -before)} {when}"
    if before > 0 > now:
        return f"turned to a loss from a profit of {_amount(key, before)} {when}"
    p = pct(now, before)
    if p is None:
        return None
    word = "up" if p > 0 else "down" if p < 0 else "flat"
    out = f"{word} {abs(p):g}% {when}" if p else f"flat {when}"
    return out + (f" (from {_amount(key, before)})" if show_from else "")


def _pick(rows: list[Filed], basis: str, target: date) -> Filed | None:
    same = [r for r in rows if r.basis == basis and abs((r.period_end - target).days) <= NEAR_DAYS]
    return max(same, key=lambda r: r.filed_at) if same else None


def summarize(rows: list[Filed], anchor: datetime) -> dict[str, Any] | None:
    """The stock's results quarter behind news first seen at ``anchor`` (a filing from a day before it on),
    consolidated when filed, against the same quarter a year earlier and the previous quarter."""
    recent = [r for r in rows if r.filed_at >= anchor - CURRENT_WITHIN]
    if not recent:
        return None
    end = max(r.period_end for r in recent)
    bases = {r.basis for r in recent if r.period_end == end}
    basis = "consolidated" if "consolidated" in bases else "standalone"
    cur = _pick(rows, basis, end)
    if cur is None:
        return None
    year_ago = _pick(rows, basis, end - timedelta(days=365))
    prev = _pick(rows, basis, end - timedelta(days=91))
    now = derive(cur.format, cur.values)
    ya = derive(cur.format, year_ago.values) if year_ago else {}
    pq = derive(cur.format, prev.values) if prev else {}
    quarter = fiscal_label(end)
    lines: dict[str, dict[str, Any]] = {}
    facts: list[dict[str, Any]] = []
    text: list[str] = [
        f"{cur.symbol} {quarter} results ({basis}, quarter ended {end:%d %b %Y}), from the exchange XBRL:"
    ]
    for ln in BANK if cur.format == "bank" else IND_AS:
        v = now.get(ln.key)
        if v is None:
            continue
        entry: dict[str, Any] = {
            "value": v, "year_ago": ya.get(ln.key), "prev_quarter": pq.get(ln.key),
            "yoy_pct": pct(v, ya.get(ln.key)), "qoq_pct": pct(v, pq.get(ln.key)),
        }  # fmt: skip
        parts = [f"{ln.label} {_amount(ln.key, v)} in {quarter}"]
        if ya.get(ln.key) is not None:
            parts.append(_change(ln.key, v, ya[ln.key], "on the year", True) or "")
        if pq.get(ln.key) is not None:
            parts.append(_change(ln.key, v, pq[ln.key], "on the quarter", False) or "")
        if ln.margin_of:
            m, m_ya = margin(v, now.get(ln.margin_of)), margin(ya.get(ln.key), ya.get(ln.margin_of))
            entry["margin_pct"], entry["margin_year_ago_pct"] = m, m_ya
            if m is not None:
                parts.append(
                    f"margin {m:g}%" + (f" against {m_ya:g}% a year earlier" if m_ya is not None else "")
                )
        statement = ", ".join(p for p in parts if p)
        lines[ln.key] = entry
        text.append(f"- {statement}.")
        facts.append({"statement": statement, "material": ln.material, "source": "xbrl"})
    exc = now.get("exceptional")
    if exc and abs(exc) >= CRORE:
        kind = "charge" if exc < 0 else "gain"
        s = f"Includes an exceptional {kind} of {_amount('x', abs(exc))} in {quarter}"
        text.append(f"- {s}.")
        facts.append({"statement": s, "material": False, "source": "xbrl"})
    if not lines:
        return None
    if year_ago is None:
        text.append("- No year-earlier quarter on file.")
    return {
        "symbol": cur.symbol, "quarter": quarter, "period_end": end.isoformat(), "basis": basis,
        "format": cur.format, "filed_at": cur.filed_at.isoformat(),
        "available_at": cur.available_at.isoformat(),
        "year_ago_end": year_ago.period_end.isoformat() if year_ago else None,
        "prev_quarter_end": prev.period_end.isoformat() if prev else None,
        "lines": lines, "text": "\n".join(text), "facts": facts,
    }  # fmt: skip


__all__ = ["crore", "derive", "fiscal_label", "margin", "pct", "summarize"]
