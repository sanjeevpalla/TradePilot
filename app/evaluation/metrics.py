"""Evaluation of the system's readings against the hand-labelled set (HLD §10.2), pure.

An item is one labelled (cluster, stock) with what the system read for it at the labelled cluster version:
the final direction for the stock, the LLM's and FinBERT's directions, the event type and the linked stock.

- Direction accuracy: positive vs negative; items labelled neutral are excluded (a neutral prediction for a
  non-neutral label counts as wrong).
- Event-type accuracy: over every item.
- Entity accuracy: the linked stock is the true subject (labelled ``true_symbol``).

The same items build the evidence calibration table (§5.3.1): direction accuracy per source tier, event-type
origin and model agreement, plus the coarser tier-only and overall cells used as fallbacks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    label_direction: int
    label_event_type: str
    true_symbol: str | None
    symbol: str  # linked by the system
    direction: int | None  # the system's final direction for the stock
    llm_direction: int | None
    finbert_direction: int | None
    event_type: str
    source_tier: str
    event_type_origin: str
    model_agreement: str  # yes / no / none

    def disagrees(self) -> bool:
        """Label and system differ: the item gets a second pass."""
        return (
            self.direction != self.label_direction
            or self.event_type != self.label_event_type
            or self.true_symbol != self.symbol
        )


def _acc(items: Iterable[Item], ok: Callable[[Item], bool]) -> tuple[int, float | None]:
    xs = list(items)
    return len(xs), (round(sum(ok(x) for x in xs) / len(xs), 4) if xs else None)


def direction_acc(items: Sequence[Item], pred: Callable[[Item], int | None]) -> tuple[int, float | None]:
    return _acc((x for x in items if x.label_direction != 0), lambda x: pred(x) == x.label_direction)


def evaluate(items: Sequence[Item], targets: dict[str, float]) -> dict:
    n_dir, d = direction_acc(items, lambda x: x.direction)
    n_et, e = _acc(items, lambda x: x.event_type == x.label_event_type)
    n_en, en = _acc(items, lambda x: x.true_symbol == x.symbol)
    with_llm = [x for x in items if x.llm_direction is not None]
    with_fb = [x for x in items if x.finbert_direction is not None]
    metrics = {
        "direction": {"n": n_dir, "accuracy": d, "target": targets["direction"]},
        "event_type": {"n": n_et, "accuracy": e, "target": targets["event_type"]},
        "entity": {"n": n_en, "accuracy": en, "target": targets["entity"]},
    }
    for m in metrics.values():
        m["passed"] = None if m["accuracy"] is None else m["accuracy"] >= m["target"]
    components = {
        "llm": dict(zip(("n", "accuracy"), direction_acc(with_llm, lambda x: x.llm_direction), strict=True)),
        "finbert": dict(
            zip(("n", "accuracy"), direction_acc(with_fb, lambda x: x.finbert_direction), strict=True)
        ),
    }
    confusion: dict[str, int] = {}
    for x in items:
        k = f"{x.label_direction:+d}->{'none' if x.direction is None else f'{x.direction:+d}'}"
        confusion[k] = confusion.get(k, 0) + 1
    return {
        "items": len(items),
        "metrics": metrics,
        "components": components,
        "direction_confusion": confusion,
    }


def calibration(items: Sequence[Item]) -> list[dict]:
    """Rows of the calibration table: every (tier, origin, agreement) seen, each tier, and overall."""
    groups: dict[tuple[str, str, str], list[Item]] = {}
    for x in items:
        for key in (
            (x.source_tier, x.event_type_origin, x.model_agreement),
            (x.source_tier, "*", "*"),
            ("*", "*", "*"),
        ):
            groups.setdefault(key, []).append(x)
    rows = []
    for (tier, origin, agree), xs in sorted(groups.items()):
        n_dir, d = direction_acc(xs, lambda x: x.direction)
        _, e = _acc(xs, lambda x: x.event_type == x.label_event_type)
        _, en = _acc(xs, lambda x: x.true_symbol == x.symbol)
        rows.append({
            "source_tier": tier, "event_type_origin": origin, "model_agreement": agree, "n_items": len(xs),
            "n_direction": n_dir, "direction_acc": d, "event_type_acc": e, "entity_acc": en,
        })  # fmt: skip
    return rows


__all__ = ["Item", "calibration", "direction_acc", "evaluate"]
