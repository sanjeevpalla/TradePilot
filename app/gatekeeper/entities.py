"""Entity linking by alias table (HLD §5.1.4; Spec v2 §5 "an item must link to a ticker in the universe or
be tagged as macro; otherwise it is dropped").

``config/aliases.yaml`` maps each NSE symbol to the names the press uses for it. Matching runs on the
headline only (precision over recall: the target is 95% precision, Spec v2 §12.4), whole words, longest
alias first, so "State Bank of India" wins over "Bank of India". Short all-capital aliases (acronyms such as
SBI, RIL, HUL) match case-sensitively; others ignore case. Phrases under ``_ignore`` (e.g. "Reliance Power",
not in the universe) consume their words without linking, so they cannot be read as a shorter alias.

The LLM fallback for items the table cannot match (``link_entity``, HLD §9.2) comes with the LLM client.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Literal

LinkMethod = Literal[
    "source", "alias", "macro_source", "macro_keyword", "none", "roundup", "not_universe", "not_english"
]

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

    @property
    def linked(self) -> bool:
        return bool(self.symbols) or self.macro


class AliasIndex:
    def __init__(self, aliases: dict[str, list[str]] | None):
        entries: list[tuple[str, str | None]] = []  # (alias, symbol or None for ignore phrases)
        for key, names in (aliases or {}).items():
            sym = None if key == IGNORE_KEY else str(key)
            for n in names or []:
                n = " ".join(str(n).translate(_QUOTES).split())
                if n:
                    entries.append((n, sym))
        # Longest first; stable on name so the order (and every result) is deterministic.
        entries.sort(key=lambda e: (-len(e[0]), e[0], e[1] or ""))
        self._entries = [(alias, sym, _pattern(alias)) for alias, sym in entries]
        self.symbols = {s for _, s in entries if s}

    def __len__(self) -> int:
        return len(self._entries)

    def match(self, text: str) -> list[tuple[str, str]]:
        """(symbol, alias) in order of first appearance; each span of text is used by one alias only."""
        text = text.translate(_QUOTES)
        taken: list[tuple[int, int]] = []
        found: list[tuple[int, str, str]] = []
        for alias, sym, pat in self._entries:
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

    def link(
        self, *, headline: str, source_type: str, symbol: str | None, universe: Collection[str]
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
        # 3. Alias table on the headline.
        hits = [(s, a) for s, a in self._aliases.match(headline) if s in universe]
        if hits:
            if len(hits) > self._max:  # "Stocks to watch: A, B, C, D ..." is not an event for any of them
                return LinkResult((), "roundup", macro=self._macro.tags(headline),
                                  matched=tuple(a for _, a in hits))  # fmt: skip
            return LinkResult(tuple(s for s, _ in hits), "alias", matched=tuple(a for _, a in hits))
        # 4. Macro keywords. Filings are never macro.
        if source_type != "filing" and self._macro.tags(headline):
            return LinkResult((), "macro_keyword", macro=True)
        return LinkResult((), "none")
