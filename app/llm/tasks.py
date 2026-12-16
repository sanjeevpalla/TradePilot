"""LLM task methods (HLD §9.2): each builds its input, schema and output model, then calls LlmClient.run."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.llm.client import LlmClient, LlmResult
from app.llm.grounding import grounded

EVENT_TYPES = [
    "results", "mna", "regulatory", "order_win", "litigation", "block_deal", "promoter",
    "rating", "management", "sector_macro", "social", "routine", "other",
]  # fmt: skip
DIRECTION = {"positive": 1, "negative": -1, "neutral": 0}
MAX_FACTS = 5


@dataclass(frozen=True)
class Report:
    item_id: int
    publisher: str
    published_at: datetime
    headline: str
    text: str  # summary or filing text, already trimmed


class Fact(BaseModel):
    statement: str
    material: bool


class SymbolDirection(BaseModel):
    symbol: str
    direction: Literal["positive", "negative", "neutral"]


class EventReading(BaseModel):
    event_type: str | None = None
    directions: list[SymbolDirection]
    magnitude: Literal["minor", "standard"]
    facts: list[Fact] = Field(default_factory=list)


def _schema(with_event_type: bool) -> dict:
    props: dict = {
        "directions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "direction": {"type": "string", "enum": list(DIRECTION)},
                },
                "required": ["symbol", "direction"],
                "additionalProperties": False,
            },
        },
        "magnitude": {"type": "string", "enum": ["minor", "standard"]},
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"statement": {"type": "string"}, "material": {"type": "boolean"}},
                "required": ["statement", "material"],
                "additionalProperties": False,
            },
        },
    }
    required = ["directions", "magnitude", "facts"]
    if with_event_type:
        props = {"event_type": {"type": "string", "enum": EVENT_TYPES}, **props}
        required = ["event_type", *required]
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


_TAG = re.compile(r"</?\s*(?:report|headlines|card|review)\b[^>]*>", re.IGNORECASE)


def _defang(text: str) -> str:
    """Input text cannot open or close the blocks the prompts use (HLD §12: article text stays data)."""
    return _TAG.sub(lambda m: m.group(0).replace("<", "‹").replace(">", "›"), text)


def _render(payload: dict) -> str:
    lines = []
    syms = payload["symbols"]
    lines.append("Symbols: " + (", ".join(f"{s} ({n})" for s, n in syms.items()) if syms else "none (macro)"))
    if payload["event_type"]:
        lines.append(f"Event type (fixed by the exchange category): {payload['event_type']}")
    else:
        lines.append("Event type: choose one")
    for i, r in enumerate(payload["reports"], 1):
        source = _defang(str(r["publisher"])).replace('"', "'")
        lines.append(f'\n<report n="{i}" source="{source}" published="{r["published_at"]}">')
        lines.append(f"Headline: {_defang(r['headline'])}")
        if r["text"]:
            lines.append(_defang(r["text"]))
        lines.append("</report>")
    return "\n".join(lines)


async def extract_event(
    llm: LlmClient,
    *,
    symbols: dict[str, str],  # symbol -> company name; empty for a macro cluster
    reports: Sequence[Report],
    fixed_event_type: str | None,
) -> tuple[LlmResult, EventReading | None]:
    """Direction per symbol, magnitude and facts; the event type too unless a filing rule set it (§5.3.1)."""
    payload = {
        "symbols": dict(sorted(symbols.items())),
        "event_type": fixed_event_type,
        "reports": [
            {
                "publisher": r.publisher,
                "published_at": r.published_at.isoformat(timespec="minutes"),
                "headline": r.headline,
                "text": r.text,
            }  # fmt: skip
            for r in reports
        ],
    }
    res = await llm.run(
        "extract_event", payload, _render(payload), _schema(fixed_event_type is None), EventReading
    )
    if not res.ok or res.output is None:
        return res, None
    reading = EventReading.model_validate(res.output)
    reading.facts = reading.facts[:MAX_FACTS]
    return res, reading


# --- merge_facts (Researcher, HLD §5.2, §9.2) ------------------------------------------------------------

MAX_MERGED_FACTS = 6


class MergedFact(BaseModel):
    statement: str
    material: bool
    reports: list[int]  # report numbers (1-based) that state it
    conflict: bool = False  # the reports give different figures for it


class MergedEvent(BaseModel):
    headline: str
    facts: list[MergedFact] = Field(default_factory=list)


MERGE_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "statement": {"type": "string"},
                    "material": {"type": "boolean"},
                    "reports": {"type": "array", "items": {"type": "integer"}},
                    "conflict": {"type": "boolean"},
                },
                "required": ["statement", "material", "reports", "conflict"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["headline", "facts"],
    "additionalProperties": False,
}


def _render_merge(payload: dict) -> str:
    lines = []
    syms = payload["symbols"]
    lines.append("Symbols: " + (", ".join(f"{s} ({n})" for s, n in syms.items()) if syms else "none (macro)"))
    lines.append("\nFacts read so far (may repeat or conflict):")
    lines += [f"- {_defang(f)}" for f in payload["facts"]] or ["- none"]
    for i, r in enumerate(payload["reports"], 1):
        source = _defang(str(r["publisher"])).replace('"', "'")
        lines.append(f'\n<report n="{i}" source="{source}" published="{r["published_at"]}">')
        lines.append(f"Headline: {_defang(r['headline'])}")
        if r["text"]:
            lines.append(_defang(r["text"]))
        lines.append("</report>")
    return "\n".join(lines)


async def merge_facts(
    llm: LlmClient,
    *,
    symbols: dict[str, str],
    reports: Sequence[Report],
    facts: Sequence[str],
) -> tuple[LlmResult, MergedEvent | None]:
    """One canonical event from several reports of it: a neutral headline and the facts, each with the
    reports that state it, duplicates merged and conflicting figures marked (HLD §5.2). A report number
    outside the reports is removed; a fact left with none is dropped. The caller checks each fact's numbers
    against its own reports (grounding)."""
    payload = {
        "symbols": dict(sorted(symbols.items())),
        "facts": list(facts),
        "reports": [
            {"publisher": r.publisher, "published_at": r.published_at.isoformat(timespec="minutes"),
             "headline": r.headline, "text": r.text}
            for r in reports
        ],
    }  # fmt: skip
    res = await llm.run("merge_facts", payload, _render_merge(payload), MERGE_SCHEMA, MergedEvent)
    if not res.ok or res.output is None:
        return res, None
    merged = MergedEvent.model_validate(res.output)
    n = len(reports)
    kept = []
    for f in merged.facts:
        f.reports = sorted({k for k in f.reports if 1 <= k <= n})
        if f.reports and f.statement.strip():
            kept.append(f)
    merged.facts = kept[:MAX_MERGED_FACTS]
    merged.headline = " ".join(merged.headline.split())
    return res, merged


# --- flag_geo_risk (Global Analyst, HLD §5.3) -----------------------------------------------------------


class GeoRisk(BaseModel):
    severity: Literal["none", "elevated", "major"]
    event: str
    cluster_ids: list[int]


GEO_SCHEMA = {
    "type": "object",
    "properties": {
        "severity": {"type": "string", "enum": ["none", "elevated", "major"]},
        "event": {"type": "string"},
        "cluster_ids": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["severity", "event", "cluster_ids"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Headline:
    cluster_id: int
    published_at: datetime
    publisher: str
    headline: str


async def flag_geo_risk(
    llm: LlmClient, *, as_of: datetime, headlines: Sequence[Headline], gdelt: dict[str, float]
) -> tuple[LlmResult, GeoRisk | None]:
    """Major geopolitical risk-off flag from recent macro clusters. Ids not in the input are removed."""
    payload = {
        "as_of": as_of.isoformat(timespec="minutes"),
        "headlines": [
            {
                "id": h.cluster_id,
                "published_at": h.published_at.isoformat(timespec="minutes"),
                "source": h.publisher,
                "headline": h.headline,
            }  # fmt: skip
            for h in headlines
        ],
        "gdelt": {k: round(v, 2) for k, v in sorted(gdelt.items())},
    }
    lines = [f"Now: {payload['as_of']}"]
    if payload["gdelt"]:
        lines.append("GDELT last 15 min: " + ", ".join(f"{k} {v}" for k, v in payload["gdelt"].items()))
    lines.append("<headlines>")
    lines += [
        f"[{h['id']}] {h['published_at']} {_defang(str(h['source']))}: {_defang(h['headline'])}"
        for h in payload["headlines"]
    ]
    lines.append("</headlines>")
    res = await llm.run("flag_geo_risk", payload, "\n".join(lines), GEO_SCHEMA, GeoRisk)
    if not res.ok or res.output is None:
        return res, None
    geo = GeoRisk.model_validate(res.output)
    known = {h.cluster_id for h in headlines}
    geo.cluster_ids = [i for i in geo.cluster_ids if i in known]
    if geo.severity != "none" and not geo.cluster_ids:
        geo.severity = "none"  # a flag must point at a headline it was given
    return res, geo


# -- explain_card (HLD §5.6) ---------------------------------------------------------------------------------


class CardWhy(BaseModel):
    why: str


WHY_SCHEMA = {
    "type": "object",
    "properties": {"why": {"type": "string"}},
    "required": ["why"],
    "additionalProperties": False,
}


async def explain_card(llm: LlmClient, facts: dict) -> tuple[LlmResult, str | None, str | None]:
    """(result, sentence, rejected draft). The sentence is None when the model failed or used a number that
    is not in the inputs: the caller keeps the template sentence and stores the draft for review."""
    lines = [_defang(f"{k}: {v}") for k, v in facts.items() if v not in (None, "", [])]
    res = await llm.run(
        "explain_card", facts, "<card>\n" + "\n".join(lines) + "\n</card>", WHY_SCHEMA, CardWhy
    )
    if not res.ok or res.output is None:
        return res, None, None
    why = " ".join(str(res.output["why"]).split())
    if not why or not grounded(why, lines):
        return res, None, why or None
    return res, why, None


# -- draft_card_review (HLD §10.3) ---------------------------------------------------------------------------

REVIEW_CAUSES = [
    "sentiment_wrong", "priced_in", "too_slow", "technical_failure",
    "macro_shock", "execution", "normal_variance",
]  # fmt: skip


class ReviewDraft(BaseModel):
    cause: str  # one of REVIEW_CAUSES (enforced by the schema's enum)
    reason: str


REVIEW_SCHEMA = {
    "type": "object",
    "properties": {"cause": {"type": "string", "enum": REVIEW_CAUSES}, "reason": {"type": "string"}},
    "required": ["cause", "reason"],
    "additionalProperties": False,
}


async def draft_card_review(
    llm: LlmClient, facts: dict, suggestion: str
) -> tuple[LlmResult, str | None, str | None, bool]:
    """(result, cause, reason, grounded). The cause is kept even when the reason uses a number that is not
    in the facts; such a reason is returned with grounded=False so it is shown as unchecked."""
    payload = facts | {"rule_suggestion": suggestion}
    lines = [_defang(f"{k}: {v}") for k, v in payload.items() if v not in (None, "", [])]
    res = await llm.run(
        "draft_card_review",
        payload,
        "<review>\n" + "\n".join(lines) + "\n</review>",
        REVIEW_SCHEMA,
        ReviewDraft,
    )
    if not res.ok or res.output is None:
        return res, None, None, False
    reason = " ".join(str(res.output["reason"]).split()) or None
    return res, str(res.output["cause"]), reason, reason is None or grounded(reason, lines)


# --- link_entity / suggest_aliases (Collectors, HLD §5.1.4, §9.2) ---------------------------------------


class EntityLink(BaseModel):
    symbol: str
    name: str  # the words in the item that name the company


class EntityLinks(BaseModel):
    links: list[EntityLink]


LINK_SCHEMA = {
    "type": "object",
    "properties": {
        "links": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"symbol": {"type": "string"}, "name": {"type": "string"}},
                "required": ["symbol", "name"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["links"],
    "additionalProperties": False,
}


async def link_entity(
    llm: LlmClient,
    *,
    headline: str,
    summary: str,
    publisher: str,
    candidates: dict[str, list[str]],  # symbol -> names it is known by
    max_links: int,
) -> tuple[LlmResult, list[EntityLink] | None]:
    """Which candidate companies the item is about. A symbol outside the candidates, or a name that is not
    in the item, is removed: the LLM only chooses, it never adds a stock (precision over recall)."""
    payload = {
        "headline": headline,
        "summary": summary,
        "publisher": publisher,
        "candidates": {k: candidates[k] for k in sorted(candidates)},
    }
    lines = ["Candidates:"]
    lines += [f"- {sym}: {' / '.join(names)}" for sym, names in payload["candidates"].items()]
    lines.append(f'\n<report source="{_defang(publisher).replace(chr(34), chr(39))}">')
    lines.append(f"Headline: {_defang(headline)}")
    if summary:
        lines.append(_defang(summary))
    lines.append("</report>")
    res = await llm.run("link_entity", payload, "\n".join(lines), LINK_SCHEMA, EntityLinks)
    if not res.ok or res.output is None:
        return res, None
    text = f"{headline}\n{summary}".lower()
    out: list[EntityLink] = []
    for lk in EntityLinks.model_validate(res.output).links:
        name = " ".join(lk.name.split())
        if (
            lk.symbol in candidates
            and name
            and name.lower() in text
            and lk.symbol not in {o.symbol for o in out}
        ):
            out.append(EntityLink(symbol=lk.symbol, name=name))
    return res, out[:max_links]


class AliasSuggestions(BaseModel):
    aliases: list[str]


ALIAS_SCHEMA = {
    "type": "object",
    "properties": {"aliases": {"type": "array", "items": {"type": "string"}}},
    "required": ["aliases"],
    "additionalProperties": False,
}


async def suggest_aliases(
    llm: LlmClient,
    *,
    symbol: str,
    names: Sequence[str],  # legal name and aliases it already has
    headlines: Sequence[str],  # items an LLM linked to it, if any
    max_aliases: int = 5,
) -> tuple[LlmResult, list[str] | None]:
    """Names the press uses for the company, for the review queue (never added without approval)."""
    payload = {"symbol": symbol, "names": list(names), "headlines": list(headlines)}
    lines = [f"Symbol: {symbol}", "Known names: " + (", ".join(names) or "none")]
    if headlines:
        lines.append("<headlines>")
        lines += [f"- {_defang(h)}" for h in headlines]
        lines.append("</headlines>")
    res = await llm.run("suggest_aliases", payload, "\n".join(lines), ALIAS_SCHEMA, AliasSuggestions)
    if not res.ok or res.output is None:
        return res, None
    known = {n.lower() for n in names}
    out: list[str] = []
    for a in AliasSuggestions.model_validate(res.output).aliases:
        a = " ".join(a.split())
        if a and a.lower() not in known and a.lower() not in {o.lower() for o in out}:
            out.append(a)
    return res, out[:max_aliases]
