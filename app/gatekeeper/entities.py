"""Entity linking by alias table (HLD §5.1.4; Spec v2 §5 "an item must link to a ticker in the universe or
be tagged as macro; otherwise it is dropped").

``config/aliases.yaml`` maps each NSE symbol to the names the press uses for it. Matching runs on the
headline only (precision over recall: the target is 95% precision, Spec v2 §12.4), whole words, longest
alias first, so "State Bank of India" wins over "Bank of India". Short all-capital aliases (acronyms such as
SBI, RIL, HUL) match case-sensitively; others ignore case. Phrases under ``_ignore`` (e.g. "Reliance Power",
not in the universe) consume their words without linking, so they cannot be read as a shorter alias.

Items the table cannot match go to the LLM fallback (``link_entity``, HLD §9.2) only when a headline word
is a distinctive word of some universe company's aliases (``CandidateIndex``): the LLM then picks among those
few candidates, or none. Aliases approved in the review queue join the table from their approval time on.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

LinkMethod = Literal[
    "source", "alias", "macro_source", "macro_keyword", "none", "roundup", "not_universe", "not_english",
    "llm", "llm_none", "llm_failed", "llm_rejected", "manual",
]  # fmt: skip

IGNORE_KEY = "_ignore"
_QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def is_english(text: str) -> bool:
    """At least half the letters are Latin. Other scripts (PIB's Hindi releases) are dropped: the embedding
    model and the alias table are English."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    return sum(c.isascii() for c in letters) / len(letters) >= 0.5


def _is_acronym(alias: str) -> bool:
    letters = alias.replace("&", "").replace("-", "")
    return letters.isalnum() and letters.isupper() and len(alias) <= 5


def _pattern(alias: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(w) for w in alias.split())
    flags = 0 if _is_acronym(alias) else re.IGNORECASE
    return re.compile(rf"(?<![\w&]){body}(?![\w&])", flags)


@dataclass(frozen=True)
class LinkResult:
    symbols: tuple[str, ...]
    method: LinkMethod
    macro: bool = False
    matched: tuple[str, ...] = field(default_factory=tuple)  # aliases that matched (audit)
    candidates: tuple[str, ...] = field(default_factory=tuple)  # shown to the LLM fallback
    confirmed: bool | None = None  # an LLM link: approved (True) or not yet reviewed (None)

    @property
    def linked(self) -> bool:
        return bool(self.symbols) or self.macro


def clean_alias(name: str) -> str:
    return " ".join(str(name).translate(_QUOTES).split())


class AliasIndex:
    """``extra`` are aliases approved in the review queue: (symbol, alias, approved at). Each matches only
    text seen at or after its approval (point in time: a replay links an old item as it was linked then)."""

    def __init__(
        self,
        aliases: dict[str, list[str]] | None,
        extra: Iterable[tuple[str, str, datetime]] = (),
    ):
        self.base = aliases or {}
        self.extra = list(extra)
        entries: list[tuple[str, str | None, datetime | None]] = []  # (alias, symbol or None, since)
        for key, names in (aliases or {}).items():
            sym = None if key == IGNORE_KEY else str(key)
            for n in names or []:
                n = clean_alias(n)
                if n:
                    entries.append((n, sym, None))
        for sym, n, since in self.extra:
            n = clean_alias(n)
            if n:
                entries.append((n, sym, since))
        # Longest first; stable on name so the order (and every result) is deterministic.
        entries.sort(key=lambda e: (-len(e[0]), e[0], e[1] or "", e[2].timestamp() if e[2] else 0.0))
        self._entries = [(alias, sym, since, _pattern(alias)) for alias, sym, since in entries]
        self.symbols = {s for _, s, _ in entries if s}
        self.names: dict[str, list[str]] = {}
        for alias, sym, _ in entries:
            if sym and alias not in self.names.setdefault(sym, []):
                self.names[sym].append(alias)

    def __len__(self) -> int:
        return len(self._entries)

    def match(self, text: str, at: datetime | None = None) -> list[tuple[str, str]]:
        """(symbol, alias) in order of first appearance; each span of text is used by one alias only.
        ``at`` is when the text was seen: approved aliases count from their approval on (None: all count)."""
        text = text.translate(_QUOTES)
        taken: list[tuple[int, int]] = []
        found: list[tuple[int, str, str]] = []
        for alias, sym, since, pat in self._entries:
            if since is not None and at is not None and since > at:
                continue
            for m in pat.finditer(text):
                s, e = m.span()
                if any(s < te and ts < e for ts, te in taken):
                    continue
                taken.append((s, e))
                if sym is not None:
                    found.append((s, sym, alias))
        found.sort()
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for _, sym, alias in found:
            if sym not in seen:
                seen.add(sym)
                out.append((sym, alias))
        return out


# Alias words that say nothing about which company is meant: they never make a headline an LLM candidate.
_GENERIC = """
and the of for with from india indian bharat hindustan national state union central federal punjab limited
ltd corporation corp company group global international united new first bank banks banking finance
financial fincorp capital credit securities asset assets management mutual fund funds insurance life general
investment investments holdings trust power energy green renewable renewables solar oil gas petroleum coal
steel metals mining cement chemicals chemical fertilisers fertilizers pharma pharmaceuticals laboratories
labs healthcare hospitals health industries industrial enterprises services solutions systems software
technologies technology tech digital infotech info data networks communications telecom media motors motor
auto automobiles electric electricals electronics engineering construction infrastructure infra projects
realty housing homes home estates properties ports port airports airport logistics shipping aviation
airlines rail railway consumer products foods food retail fashion textiles exchange commodity commodities
developers development heavy defence aerospace marine agro agri sugar paper paints tubes tyres cables wires
gold jewellers star blue one max sun yes life shares share stock stocks market markets city small wealth
hotels hotel card cards payment payments forge forgings vehicles vehicle passenger towers tower platforms
natural computer precision force aluminium asian supreme maharashtra anand
"""
GENERIC_WORDS = frozenset(_GENERIC.split())


class CandidateIndex:
    """Headline words that are a distinctive word of a universe company's aliases ("Kotak", "Polycab",
    "Adani"): an item the alias table missed goes to the LLM fallback only when it has one."""

    def __init__(self, aliases: AliasIndex):
        self._words: dict[str, set[str]] = {}
        for sym, names in aliases.names.items():
            for n in names:
                for w in re.findall(r"[A-Za-z][A-Za-z&']*", n):
                    w = w.strip("'").lower()
                    if len(w) >= 4 and w not in GENERIC_WORDS:
                        self._words.setdefault(w, set()).add(sym)

    def candidates(self, text: str, universe: Collection[str], limit: int) -> list[str]:
        """Universe symbols named by a capitalised headline word, most specific word first."""
        found: dict[str, int] = {}
        for w in re.findall(r"[A-Za-z][A-Za-z&']*", text.translate(_QUOTES)):
            if not w[0].isupper():
                continue
            syms = self._words.get(w.strip("'").lower().removesuffix("'s"))
            for sym in sorted(syms or ()):
                if sym in universe:
                    found[sym] = min(found.get(sym, 10**6), len(syms or ()))
        return sorted(found, key=lambda x: (found[x], x))[:limit]


class MacroTagger:
    def __init__(self, keywords: Iterable[str]):
        words = sorted({k.strip() for k in keywords if k.strip()}, key=lambda k: (-len(k), k))
        self._pats = [_pattern(w) for w in words]

    def tags(self, text: str) -> bool:
        return any(p.search(text) for p in self._pats)


class EntityLinker:
    def __init__(
        self,
        aliases: AliasIndex,
        macro: MacroTagger,
        macro_source_types: Collection[str],
        max_symbols: int,
    ):
        self._aliases = aliases
        self._macro = macro
        self._macro_types = set(macro_source_types)
        self._max = max_symbols

    @property
    def aliases(self) -> AliasIndex:
        return self._aliases

    def set_aliases(self, aliases: AliasIndex) -> None:
        self._aliases = aliases

    def link(
        self,
        *,
        headline: str,
        source_type: str,
        symbol: str | None,
        universe: Collection[str],
        at: datetime | None = None,
    ) -> LinkResult:
        if not is_english(headline):
            return LinkResult((), "not_english")
        # 1. The source names the stock (exchange filings, deals): trust it, but only universe stocks count.
        if symbol:
            if symbol in universe:
                return LinkResult((symbol,), "source")
            return LinkResult((), "not_universe")
        # 2. Regulator and statistics sources are market-wide by nature.
        if source_type in self._macro_types:
            return LinkResult((), "macro_source", macro=True)
        # 3. Alias table on the headline. An exchange filing without a source symbol ("Filer Limited: ...
        #    informed the Exchange ... listed on BSE Limited") is about its filer only: companies its text
        #    mentions (the exchange, an AMC behind an ETF, a lender) are not its subject.
        text = headline
        if source_type == "filing" and ": " in headline:
            text = headline.split(": ", 1)[0]
        hits = [(s, a) for s, a in self._aliases.match(text, at) if s in universe]
        if not hits and text is not headline:
            return LinkResult((), "not_universe")
        if hits:
            if len(hits) > self._max:  # "Stocks to watch: A, B, C, D ..." is not an event for any of them
                return LinkResult((), "roundup", macro=self._macro.tags(headline),
                                  matched=tuple(a for _, a in hits))  # fmt: skip
            return LinkResult(tuple(s for s, _ in hits), "alias", matched=tuple(a for _, a in hits))
        # 4. Macro keywords. Filings are never macro.
        if source_type != "filing" and self._macro.tags(headline):
            return LinkResult((), "macro_keyword", macro=True)
        return LinkResult((), "none")
