"""Latency budget (HLD §10.0), pure: percentiles, the trader delay for realistic fills, and the stage chain.

Processing is measured from ``fetched_at`` (TradePilot first stored the item) to the card sent. Source lag
(``published_at`` → ``fetched_at``) is reported separately, per source. The trader's own chain (sent →
seen → order → fill) is measured from the journal, with the price move in ATR units for each segment, so
the report shows what each segment costs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.core.config import LatencyConfig

# processing stages, in order: (name, from, to)
STAGES = (
    ("gatekeeper", "fetched_at", "clustered_at"),
    ("research", "clustered_at", "researched_at"),
    ("queue", "researched_at", "run_started_at"),
    ("pipeline", "run_started_at", "run_done_at"),
    ("delivery", "run_done_at", "sent_at"),
    ("total", "fetched_at", "sent_at"),
)
# the whole chain to the entry, for taken cards: (name, from, to)
SEGMENTS = (
    ("source_lag", "published_at", "fetched_at"),
    ("processing", "fetched_at", "sent_at"),
    ("reaction", "sent_at", "seen_at"),
    ("decision", "seen_at", "order_ts"),
    ("fill", "order_ts", "entry_fill_ts"),
    ("total", "published_at", "entry_fill_ts"),
)


def pct(xs: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile (``q`` in 0..1); None when empty."""
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


@dataclass(frozen=True)
class TraderDelay:
    seconds: float
    source: str  # measured / assumed
    fills: int


def trader_delay(delays_s: Sequence[float], cfg: LatencyConfig) -> TraderDelay:
    """p75 of sent → entry fill once ``min_fills`` fills exist, else the assumed delay."""
    xs = [x for x in delays_s if x >= 0]
    if len(xs) >= cfg.min_fills:
        return TraderDelay(round(float(pct(xs, 0.75)), 1), "measured", len(xs))  # type: ignore[arg-type]
    return TraderDelay(cfg.assumed_trader_delay_s, "assumed", len(xs))


def span(chain: dict[str, datetime | None], a: str, b: str) -> float | None:
    """Seconds from ``a`` to ``b`` in the chain, or None when either is missing or the order is wrong."""
    x, y = chain.get(a), chain.get(b)
    if x is None or y is None:
        return None
    s = (y - x).total_seconds()
    return s if s >= 0 else None


def summary(xs: Sequence[float], budget: float | None = None) -> dict:
    p95 = pct(xs, 0.95)
    out = {"n": len(xs), "p50": _r(pct(xs, 0.5)), "p95": _r(p95), "budget_s": budget}
    out["over_budget"] = None if budget is None or p95 is None else p95 > budget
    return out


def stage_report(chains: Sequence[dict], cfg: LatencyConfig) -> list[dict]:
    """p50 / p95 per processing stage against its budget."""
    out = []
    for name, a, b in STAGES:
        xs = [s for c in chains if (s := span(c, a, b)) is not None]
        out.append({"stage": name, "start": a, "end": b} | summary(xs, cfg.budgets_s.get(name)))
    return out


def by_key(chains: Sequence[dict], key: str, a: str, b: str, budget: float | None = None) -> list[dict]:
    """p50 / p95 of ``a`` → ``b`` per value of ``key`` (e.g. per source), most items first."""
    groups: dict[str, list[float]] = {}
    for c in chains:
        s = span(c, a, b)
        if s is not None:
            groups.setdefault(str(c.get(key) or "unknown"), []).append(s)
    rows = [{key: k} | summary(v, budget) for k, v in groups.items()]
    return sorted(rows, key=lambda r: -r["n"])


def segment_report(chains: Sequence[dict]) -> list[dict]:
    """Each segment of the chain to the entry: p50 / p95 seconds, and the average price move in ATR units
    in the card's direction over the segment (positive: the move ran away before the trader was in)."""
    out = []
    for name, a, b in SEGMENTS:
        xs = [s for c in chains if (s := span(c, a, b)) is not None]
        moves = [m for c in chains if (m := _move(c, a, b)) is not None]
        row = {"segment": name, "start": a, "end": b} | summary(xs)
        row |= {"move_atr": _r(sum(moves) / len(moves), 3) if moves else None, "move_n": len(moves)}
        out.append(row)
    return out


def _move(c: dict, a: str, b: str) -> float | None:
    px, atr, d = c.get("prices") or {}, c.get("atr"), c.get("direction")
    pa, pb = px.get(a), px.get(b)
    if pa is None or pb is None or not atr or not d:
        return None
    return d * (pb - pa) / atr


def _r(x: float | None, n: int = 1) -> float | None:
    return None if x is None else round(x, n)


__all__ = [
    "SEGMENTS",
    "STAGES",
    "TraderDelay",
    "by_key",
    "pct",
    "segment_report",
    "span",
    "stage_report",
    "summary",
    "trader_delay",
]
