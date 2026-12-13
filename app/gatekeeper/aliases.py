"""Build ``config/aliases.yaml`` (HLD §5.1.4): company names -> NSE symbol, for the day's F&O universe.

Candidates come from the legal name NSE puts on each filing (``sm_name``, e.g. "Maruti Suzuki India Limited")
and the Kite instrument name (truncated, e.g. "APOLLO HOSPITALS ENTER. L"). Each name gives variants
without its legal form ("Limited", "Corporation") and without a trailing "India". A one-word variant is
kept only when it is distinctive: group names (Tata, Adani, Bajaj ...) and common words are not aliases.

The file is reviewed by hand. A rebuild keeps every alias already in it (hand-added abbreviations such as
RIL or L&T, and the ``_ignore`` list) and only adds new candidates.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

import yaml

from app.gatekeeper.entities import IGNORE_KEY

_LEGAL = {"limited", "ltd", "ltd.", "(ltd)"}
_FORM = {"corporation", "corp", "corp.", "company", "co", "co.", "inc"}
_COUNTRY = {"india", "(india)", "(i)"}
# One-word aliases that would match other companies or ordinary words. Distinctive brands (Infosys, Titan,
# Polycab) stay allowed.
_NOT_ALONE = {
    "tata",
    "adani",
    "bajaj",
    "birla",
    "aditya",
    "jindal",
    "godrej",
    "mahindra",
    "hdfc",
    "icici",
    "kotak",
    "sbi",
    "lic",
    "hindustan",
    "bharat",
    "indian",
    "india",
    "national",
    "state",
    "union",
    "central",
    "federal",
    "punjab",
    "power",
    "oil",
    "gas",
    "coal",
    "steel",
    "bank",
    "cement",
    "finance",
    "capital",
    "life",
    "general",
    "insurance",
    "motors",
    "auto",
    "energy",
    "green",
    "ports",
    "petroleum",
    "chemicals",
    "pharma",
    "laboratories",
    "industries",
    "enterprises",
    "solutions",
    "services",
    "global",
    "international",
    "united",
    "max",
    "one",
    "star",
    "blue",
    "angel",
    "apollo",
    "info",
    "idea",
    "phoenix",
    "supreme",
    "prestige",
}
_PLAIN = {
    "BANK",
    "LIFE",
    "AUTO",
    "INFO",
    "GAS",
    "OIL",
    "AND",
    "OF",
    "THE",
    "ONE",
    "MAX",
    "STAR",
    "BLUE",
    "CORP",
    "LTD",
    "CO",
    "INC",
    "IND",
    "FIN",
    "SER",
    "SERV",
    "SOFT",
    "TECH",
    "DOCK",
    "PORT",
    "RAIL",
    "WIND",
    "ZINC",
    "GRID",
    "LABS",
    "CITY",
    "DATA",
    "HERO",
    "TUBE",
    "FOOD",
    "MART",
    "MEGA",
    "SUN",
    "YES",
}
_TRUNC = re.compile(r"\S*\.$")  # Kite truncates long names: "APOLLO HOSPITALS ENTER. L"


def _title(name: str) -> str:
    """'BHARAT PETROLEUM CORP' -> 'Bharat Petroleum Corp'. In an all-caps name, short words that are not
    plain English (ABB, NMDC, BHEL, L&T) are kept as acronyms. Mixed-case names are left as they are."""
    if not name.isupper():
        return name
    out = []
    for w in name.split():
        acronym = len(w) <= 4 and w not in _PLAIN and w.replace("&", "").isalpha()
        out.append(w if acronym else w.capitalize())
    return " ".join(out)


def _strip(words: list[str], drop: set[str]) -> list[str]:
    while words and words[-1].casefold() in drop:
        words = words[:-1]
    return words


def variants(name: str, *, truncated: bool = False) -> list[str]:
    words = name.replace("  ", " ").split()
    if truncated:  # Kite: drop a truncated last word and dangling 1-2 letter tails ("ENTER. L", "CORP  LT")
        while words and (_TRUNC.match(words[-1]) or (len(words[-1]) <= 2 and len(words) > 1)):
            words = words[:-1]
    out: list[list[str]] = []
    w = _strip(words, _LEGAL)
    out.append(w)
    w2 = _strip(w, _FORM)
    out.append(w2)
    w3 = _strip(_strip(w2, _COUNTRY), {"of", "&", "and", "-"})
    out.append(w3)
    res: list[str] = []
    for v in out:
        s = _title(" ".join(v))
        if not s:
            continue
        if len(v) == 1 and (s.casefold() in _NOT_ALONE or len(s) < 4):
            continue
        if s not in res:
            res.append(s)
    return res


def candidates(symbol: str, legal_names: Iterable[str], kite_name: str | None) -> list[str]:
    out: list[str] = []
    for n in legal_names:
        for v in variants(n):
            if v not in out:
                out.append(v)
    if kite_name and not out:  # the Kite name is truncated: only when NSE gave no legal name
        for v in variants(kite_name, truncated=True):
            if v not in out:
                out.append(v)
    return out


def merge(existing: dict | None, generated: dict[str, list[str]]) -> dict[str, list[str]]:
    """Existing entries first (hand edits win); new candidates appended; symbols sorted, _ignore first."""
    existing = existing or {}
    merged: dict[str, list[str]] = {}
    for sym in sorted(set(existing) | set(generated), key=lambda k: (k != IGNORE_KEY, k)):
        cur = [str(x) for x in (existing.get(sym) or [])]
        for a in generated.get(sym, []):
            if a.casefold() not in {c.casefold() for c in cur}:
                cur.append(a)
        merged[sym] = cur
    return merged


HEADER = """\
# Company name aliases -> NSE symbol (HLD §5.1.4). Part of the config version; reviewed by hand.
#
# Matched on headlines, whole words, longest alias first. Aliases of up to 5 capital letters (SBI, RIL, L&T)
# match case-sensitively; others ignore case. "_ignore" lists names that are not universe stocks but contain
# an alias ("Reliance Power" contains "Reliance"): they consume the words without linking.
#
# Rebuild candidates (keeps everything below, adds new names): python -m app.gatekeeper aliases
"""


def dump(aliases: dict[str, list[str]]) -> str:
    body = yaml.safe_dump(aliases, allow_unicode=True, sort_keys=False, width=110, default_flow_style=None)
    return HEADER + "\n" + body
