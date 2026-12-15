"""Grounding check (HLD §5.3.1, §5.6): every number in an LLM statement must appear in the source text."""

from __future__ import annotations

import re
from collections.abc import Iterable

_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def numbers(text: str) -> set[str]:
    """Numbers in canonical form: thousands separators (Western or Indian) removed, trailing zeros of a
    decimal dropped, so "1,23,456.50" and "123456.5" match."""
    out: set[str] = set()
    for m in _NUM.findall(text or ""):
        n = m.replace(",", "")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        out.add(n.lstrip("0") or "0")
    return out


def grounded(statement: str, sources: Iterable[str], quoted: Iterable[str] = ()) -> bool:
    """``quoted``: whole strings the model was shown besides the text (a report's date, "2026-12-15"); each
    is taken out of the statement before its numbers are checked, so it vouches only for itself and its
    parts ("12", "15") cannot ground another number."""
    for q in quoted:
        statement = statement.replace(q, " ")
    need = numbers(statement)
    if not need:
        return True
    have: set[str] = set()
    for s in sources:
        have |= numbers(s)
    return need <= have
