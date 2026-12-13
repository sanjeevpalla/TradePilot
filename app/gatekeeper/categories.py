"""Exchange filing category -> event type, by rule (HLD §5.1.4, §5.3.1; config/filing_categories.yaml)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_XBRL = re.compile(r"\s*-\s*xbrl\s*$", re.I)
_UPDATE = re.compile(r"^\s*update\s*-\s*", re.I)
_SUBPARA = re.compile(r"\s*-?\s*\((?:sub-para|para)[^)]*\)\s*$", re.I)
_PUNCT = re.compile(r"[^\w]+")


def normalize_category(category: str) -> str:
    c = _UPDATE.sub("", _XBRL.sub("", category.strip()))
    c = _SUBPARA.sub("", c)
    return _PUNCT.sub(" ", c.casefold()).strip()


@dataclass(frozen=True)
class CategoryRule:
    event_type: str
    origin: str  # "rule": set by this map; "none": unmapped or "other", the LLM decides (milestone 5)


class CategoryMap:
    def __init__(self, mapping: dict[str, list[str]] | None):
        self._map: dict[str, str] = {}
        for event_type, cats in (mapping or {}).items():
            for c in cats or []:
                self._map[normalize_category(str(c))] = event_type

    def __len__(self) -> int:
        return len(self._map)

    def lookup(self, category: str | None) -> CategoryRule | None:
        """None when the category is not in the map (counted as unmapped)."""
        if not category:
            return None
        t = self._map.get(normalize_category(category))
        if t is None:
            return None
        return CategoryRule(t, "none" if t == "other" else "rule")
