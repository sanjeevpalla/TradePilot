"""Evidence grade (HLD §5.3.1), computed in code from the cluster's attributes, never from LLM confidence."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import EvidenceConfig


@dataclass(frozen=True)
class EvidenceInput:
    source_tier: str  # exchange / wire / media / research / social
    entity_confidence: str  # source / alias / macro / llm
    llm_direction: bool  # an LLM reading exists
    model_agreement: bool | None  # FinBERT vs LLM; None when either is missing
    facts_dropped: int
    material_fact_failed: bool


def direction_accuracy(cfg: EvidenceConfig, e: EvidenceInput) -> float:
    """Calibrated direction accuracy. Provisional per-tier values until evidence_calibration exists."""
    acc = cfg.provisional_accuracy.get(e.source_tier, min(cfg.provisional_accuracy.values(), default=0.5))
    if not e.llm_direction:
        acc -= cfg.finbert_only_penalty
    if e.model_agreement is False:
        acc -= cfg.disagreement_penalty
    return round(acc, 4)


def grade(cfg: EvidenceConfig, e: EvidenceInput) -> tuple[str, float]:
    acc = direction_accuracy(cfg, e)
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
