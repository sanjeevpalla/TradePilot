"""Source credibility weight w and source tier per item (Spec v2 §7.3, HLD §5.3.1)."""

from __future__ import annotations

from app.core.config import CredibilityConfig

# Best first. "exchange" covers exchange filings and regulators (RBI, SEBI, PIB).
TIERS = ("exchange", "wire", "media", "research", "social")
_TIER_BY_TYPE = {"filing": "exchange", "policy": "exchange", "news": "media", "research": "research",
                 "social": "social"}  # fmt: skip


class Credibility:
    def __init__(self, cfg: CredibilityConfig | None):
        self._cfg = cfg or CredibilityConfig(by_source_type={})

    def weight(self, source_type: str, publisher: str | None) -> float:
        c = self._cfg
        if publisher in c.by_publisher:
            return c.by_publisher[publisher]
        if publisher in c.aggregator_publishers:
            return c.aggregator_weight
        return c.by_source_type.get(source_type, c.aggregator_weight)

    def tier(self, source_type: str, publisher: str | None) -> str:
        if publisher in self._cfg.wire_publishers:
            return "wire"
        return _TIER_BY_TYPE.get(source_type, "media")


def best_tier(tiers: list[str]) -> str:
    return min(tiers, key=TIERS.index) if tiers else "media"
