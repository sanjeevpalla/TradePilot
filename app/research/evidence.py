"""Evidence grade (HLD §5.3.1), computed in code from the cluster's attributes, never from LLM confidence."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.config import EvidenceConfig


@dataclass(frozen=True)
class EvidenceInput:
    source_tier: str  # exchange / wire / media / research / social
    entity_confidence: str  # source / alias / macro / llm
    llm_direction: bool  # an LLM reading exists
    model_agreement: bool | None  # FinBERT vs LLM; None when either is missing
    facts_dropped: int
    material_fact_failed: bool
    event_type_origin: str = "none"  # rule / llm / none


def agreement_key(agreement: bool | None) -> str:
    return "none" if agreement is None else ("yes" if agreement else "no")


@dataclass
class CalibrationTable:
    """Measured direction accuracy per (source tier, event-type origin, model agreement) on the labelled set
    (HLD §5.3.1). A cell with fewer than ``min_items`` non-neutral labels falls back to the coarser cell
    (tier only, then everything); with none big enough, the provisional values apply."""

    min_items: int
    cells: dict[tuple[str, str, str], tuple[int, float | None]] = field(default_factory=dict)  # -> (n, acc)

    def lookup(self, tier: str, origin: str, agreement: str) -> tuple[float, str] | None:
        for key in ((tier, origin, agreement), (tier, "*", "*"), ("*", "*", "*")):
            n, acc = self.cells.get(key, (0, None))
            if acc is not None and n >= self.min_items:
                return acc, "/".join(key)
        return None


def direction_accuracy(cfg: EvidenceConfig, e: EvidenceInput, table: CalibrationTable | None = None) -> float:
    """Calibrated direction accuracy: the labelled set's measured accuracy for this kind of evidence when
    the calibration table has enough items, else the provisional per-tier values."""
    if table is not None:
        hit = table.lookup(e.source_tier, e.event_type_origin, agreement_key(e.model_agreement))
        if hit is not None:
            return round(hit[0], 4)
    acc = cfg.provisional_accuracy.get(e.source_tier, min(cfg.provisional_accuracy.values(), default=0.5))
    if not e.llm_direction:
        acc -= cfg.finbert_only_penalty
    if e.model_agreement is False:
        acc -= cfg.disagreement_penalty
    return round(acc, 4)


def grade(cfg: EvidenceConfig, e: EvidenceInput, table: CalibrationTable | None = None) -> tuple[str, float]:
    acc = direction_accuracy(cfg, e, table)
    primary = e.source_tier == "exchange"
    if e.model_agreement is False and not primary:
        return "C", acc  # FinBERT and the LLM disagree on a media-only cluster
    if e.entity_confidence == "llm":
        return "C", acc  # LLM-linked entity not yet confirmed
    if (
        primary
        and e.entity_confidence in ("source", "alias")
        and e.llm_direction  # FinBERT-only readings are capped at Medium conviction (HLD §9.2)
        and e.facts_dropped == 0
        and acc >= cfg.grade_a_min_accuracy
    ):
        return "A", acc
    if acc >= cfg.grade_b_min_accuracy and not e.material_fact_failed:
        return "B", acc
    return "C", acc
