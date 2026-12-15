"""Labelled evaluation set (HLD §10.2): blind labelling queue, second pass, evaluation and calibration.

The trader labels live stock clusters on the Evaluation tab without seeing the system's reading (no
anchoring). After each label the reading is shown; when the two differ, the item waits for a second pass
where the trader confirms or corrects the label. Accuracy is measured on the latest label of every item;
the evidence calibration table is rebuilt from the same items and read by the Researcher.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.db.models import (
    AlphaDecayResult,
    Candidate,
    EvalLabel,
    EventCluster,
    EventClusterVersion,
    EvidenceCalibration,
    Journal,
    NewsItem,
    TradeCard,
)
from app.db.repos import delivery as delivery_repo
from app.evaluation.alpha_decay import MINUTE, Event, aggregate, measure, p75, too_fast
from app.evaluation.metrics import Item, calibration, evaluate
from app.research.evidence import CalibrationTable, agreement_key

EXCERPT = 600


def reading(v: EventClusterVersion, symbol: str) -> dict:
    """What the system read for one stock at a cluster version (the S pipeline's own rule)."""
    ev = v.evidence or {}
    dirs = ev.get("directions") or {}
    llm = dirs.get(symbol)
    fb = (ev.get("finbert") or {}).get("direction")
    final = llm if llm is not None else v.direction
    return {
        "direction": None if final is None else int(final),
        "llm_direction": None if llm is None else int(llm),
        "finbert_direction": None if fb is None else int(fb),
        "event_type": v.event_type,
        "event_type_origin": v.event_type_origin,
        "model_agreement": agreement_key(v.model_agreement),
        "evidence_grade": v.evidence_grade,
        "entity_confidence": ev.get("entity_confidence"),
    }


def item(label: EvalLabel, v: EventClusterVersion) -> Item:
    r = reading(v, label.symbol)
    return Item(
        label.direction, label.event_type, label.true_symbol, label.symbol, r["direction"],
        r["llm_direction"], r["finbert_direction"], r["event_type"], v.source_tier, r["event_type_origin"],
        r["model_agreement"],
    )  # fmt: skip


async def _research_versions(
    s: AsyncSession, since: datetime, until: datetime | None = None
) -> list[tuple[EventCluster, EventClusterVersion]]:
    """Latest researched version of each stock cluster first seen since ``since`` (and up to ``until``)."""
    latest = (
        select(EventClusterVersion.cluster_id, func.max(EventClusterVersion.version).label("v"))
        .where(EventClusterVersion.stage == "research")
        .group_by(EventClusterVersion.cluster_id)
        .subquery()
    )
    stmt = (
        select(EventCluster, EventClusterVersion)
        .join(latest, latest.c.cluster_id == EventCluster.id)
        .join(
            EventClusterVersion,
            (EventClusterVersion.cluster_id == latest.c.cluster_id)
            & (EventClusterVersion.version == latest.c.v),
        )  # fmt: skip
        .where(
            EventCluster.scope == "stock",
            EventCluster.first_seen >= since,
            EventClusterVersion.direction.is_not(None),
        )
    )
    if until is not None:
        stmt = stmt.where(EventCluster.first_seen <= until)
    return [(c, v) for c, v in (await s.execute(stmt)).all()]


async def queue(
    s: AsyncSession, cfg: AppConfig, now: datetime, n: int, seed: int | None = None
) -> list[dict]:
    """Up to ``n`` unlabelled clusters, spread over source tier x event type (round robin), blind."""
    rows = await _research_versions(s, now - timedelta(days=cfg.evaluation.queue_days), now)
    done = set((await s.execute(select(EvalLabel.cluster_id, EvalLabel.symbol))).all())
    groups: dict[tuple[str, str], list] = {}
    for c, v in rows:
        if not c.symbols or (c.id, c.symbols[0]) in done:
            continue
        groups.setdefault((v.source_tier, v.event_type), []).append((c, v))
    rng = random.Random(seed if seed is not None else now.date().toordinal())
    for g in groups.values():
        rng.shuffle(g)
    keys = sorted(groups)
    rng.shuffle(keys)
    picked: list = []
    while len(picked) < n and any(groups[k] for k in keys):
        for k in keys:
            if groups[k] and len(picked) < n:
                picked.append(groups[k].pop())
    out = []
    for c, v in picked:
        items = (await s.scalars(select(NewsItem).where(NewsItem.id.in_(v.item_ids[:3])))).all()
        out.append({
            "cluster_id": c.id, "version": v.version, "symbol": c.symbols[0], "symbols": list(c.symbols),
            "headline": v.headline, "source_tier": v.source_tier, "first_seen": c.first_seen,
            "items": [{"publisher": i.publisher, "headline": i.headline, "url": i.url,
                       "text": (i.body or "")[:EXCERPT]} for i in items],
        })  # fmt: skip
    return out


async def add_label(
    s: AsyncSession, cfg: AppConfig, *, cluster_id: int, version: int, symbol: str, direction: int,
    event_type: str, materiality: str, true_symbol: str | None, notes: str | None, now: datetime,
) -> tuple[EvalLabel, dict]:  # fmt: skip
    """Store a blind label; returns it with the system's reading (now revealed)."""
    if event_type not in cfg.event_types:
        raise ValueError(f"unknown event type {event_type}")
    v = await s.get(EventClusterVersion, (cluster_id, version))
    if v is None or v.stage != "research":
        raise LookupError("no researched cluster version")
    label = EvalLabel(
        cluster_id=cluster_id, version=version, symbol=symbol, headline=v.headline, source_tier=v.source_tier,
        direction=direction, event_type=event_type, materiality=materiality,
        true_symbol=(true_symbol or "").strip().upper() or None, notes=notes, labelled_at=now,
    )  # fmt: skip
    label.needs_second_pass = item(label, v).disagrees()
    s.add(label)
    await s.flush()
    return label, reading(v, symbol)


async def second_pass(s: AsyncSession) -> list[tuple[EvalLabel, dict]]:
    stmt = (
        select(EvalLabel, EventClusterVersion)
        .join(
            EventClusterVersion,
            (EventClusterVersion.cluster_id == EvalLabel.cluster_id)
            & (EventClusterVersion.version == EvalLabel.version),
        )  # fmt: skip
        .where(EvalLabel.needs_second_pass, EvalLabel.second_pass_at.is_(None))
        .order_by(EvalLabel.labelled_at)
    )
    return [(lb, reading(v, lb.symbol)) for lb, v in (await s.execute(stmt)).all()]


async def confirm_second_pass(
    s: AsyncSession, cfg: AppConfig, label_id: int, now: datetime, **changes
) -> EvalLabel:
    lb = await s.get(EvalLabel, label_id)
    if lb is None:
        raise LookupError("no such label")
    if changes["event_type"] not in cfg.event_types:
        raise ValueError(f"unknown event type {changes['event_type']}")
    changes["true_symbol"] = (changes.get("true_symbol") or "").strip().upper() or None
    changed = False
    for k in ("direction", "event_type", "materiality", "true_symbol"):  # the full, final label
        if getattr(lb, k) != changes[k]:
            setattr(lb, k, changes[k])
            changed = True
    lb.second_pass_at, lb.changed_in_second_pass = now, changed
    return lb


async def items(s: AsyncSession) -> list[Item]:
    stmt = select(EvalLabel, EventClusterVersion).join(
        EventClusterVersion, (EventClusterVersion.cluster_id == EvalLabel.cluster_id)
        & (EventClusterVersion.version == EvalLabel.version),
    )  # fmt: skip
    return [item(lb, v) for lb, v in (await s.execute(stmt)).all()]


def targets(cfg: AppConfig) -> dict[str, float]:
    e = cfg.evaluation
    return {"direction": e.direction_target, "event_type": e.event_type_target, "entity": e.entity_target}


async def report(s: AsyncSession, cfg: AppConfig, now: datetime) -> dict:
    xs = await items(s)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    this_month = await s.scalar(
        select(func.count()).select_from(EvalLabel).where(EvalLabel.labelled_at >= month_start)
    )
    pending = await s.scalar(
        select(func.count())
        .select_from(EvalLabel)
        .where(EvalLabel.needs_second_pass, EvalLabel.second_pass_at.is_(None))
    )
    return evaluate(xs, targets(cfg)) | {
        "this_month": int(this_month or 0), "monthly_goal": cfg.evaluation.monthly_goal,
        "second_pass_pending": int(pending or 0), "calibration": await calibration_rows(s),
    }  # fmt: skip


async def rebuild_calibration(s: AsyncSession, now: datetime) -> int:
    xs = await items(s)
    rows = calibration(xs)
    for r in rows:
        s.add(EvidenceCalibration(built_at=now, labels=len(xs), **r))
    return len(rows)


async def calibration_rows(s: AsyncSession) -> list[dict]:
    built = await s.scalar(select(func.max(EvidenceCalibration.built_at)))
    if built is None:
        return []
    rows = (await s.scalars(select(EvidenceCalibration).where(EvidenceCalibration.built_at == built))).all()
    keys = ("source_tier", "event_type_origin", "model_agreement", "n_items", "n_direction", "direction_acc",
            "event_type_acc", "entity_acc", "labels", "built_at")  # fmt: skip
    return [{k: getattr(r, k) for k in keys} for r in rows]


async def load_calibration(s: AsyncSession, min_items: int) -> CalibrationTable | None:
    rows = await calibration_rows(s)
    if not rows:
        return None
    cells = {
        (r["source_tier"], r["event_type_origin"], r["model_agreement"]): (
            r["n_direction"],
            r["direction_acc"],
        )
        for r in rows
    }
    return CalibrationTable(min_items, cells)


async def labels_changed(s: AsyncSession) -> bool:
    """More labels, or later second passes, than the latest calibration build saw."""
    n = await s.scalar(select(func.count()).select_from(EvalLabel)) or 0
    last = await s.scalar(select(func.max(EvidenceCalibration.built_at)))
    if last is None:
        return n > 0
    built_n = await s.scalar(
        select(func.max(EvidenceCalibration.labels)).where(EvidenceCalibration.built_at == last)
    )
    touched = await s.scalar(select(func.max(func.coalesce(EvalLabel.second_pass_at, EvalLabel.labelled_at))))
    return n != built_n or (touched is not None and touched > last)


async def export(s: AsyncSession, path: Path) -> int:
    """The labelled set as JSON lines (``eval/datasets/labels.jsonl``), for review and version control."""
    rows = (await s.scalars(select(EvalLabel).order_by(EvalLabel.id))).all()
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = ("cluster_id", "version", "symbol", "headline", "source_tier", "direction", "event_type",
            "materiality", "true_symbol", "notes", "labelled_at", "second_pass_at",
            "changed_in_second_pass")  # fmt: skip
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps({k: getattr(r, k) for k in keys}, default=str, ensure_ascii=False) + "\n")
    return len(rows)


# -- alpha-decay study (HLD §10.0) ---------------------------------------------------------------------------


def _month_range(month: str, tz) -> tuple[datetime, datetime]:
    y, m = (int(x) for x in month.split("-"))
    start = datetime(y, m, 1, tzinfo=tz)
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=tz)
    return start, end


async def trader_delays(s: AsyncSession) -> list[float]:
    """Seconds from publication to the entry fill, for every live card the trader took."""
    stmt = (
        select(Candidate.reaction, Journal.entry_fill_ts)
        .join(TradeCard, TradeCard.candidate_id == Candidate.id)
        .join(Journal, Journal.card_id == TradeCard.id)
        .where(
            Journal.taken.is_(True),
            Journal.entry_fill_ts.is_not(None),
            TradeCard.replay_id.is_(None),
            Journal.source != "paper",  # the trader's own delay only
        )
    )
    out = []
    for rx, fill in (await s.execute(stmt)).all():
        pub = (rx or {}).get("published_at")
        if pub:
            out.append((fill - datetime.fromisoformat(pub)).total_seconds())
    return [x for x in out if x >= 0]


async def run_alpha_decay(sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, month: str,
                          now: datetime) -> dict:  # fmt: skip
    """Study one month (YYYY-MM) of researched stock events; replaces that month's rows."""
    ac = cfg.evaluation.alpha_decay
    tz = ZoneInfo(cfg.timezone)
    start, end = _month_range(month, tz)
    delay = cfg.market_data.candle_available_delay_s
    results = []
    skipped = 0
    async with sessions() as s:
        rows = [(c, v) for c, v in await _research_versions(s, start) if c.first_seen < end]
        nifty_cache: dict = {}
        for c, v in rows:
            t0 = c.first_seen.astimezone(tz)
            close = datetime.combine(t0.date(), cfg.strategy.plan.force_exit, tz)
            opened = datetime.combine(t0.date(), cfg.session.market_open, tz) + MINUTE
            horizon = min(t0 + timedelta(minutes=ac.horizon_min), close)
            if not opened <= t0 or horizon - t0 <= timedelta(seconds=max(ac.delays_s)):
                skipped += 1
                continue  # outside the session, or too late in it for the longest delay
            if t0.date() not in nifty_cache:
                nifty_cache[t0.date()] = await delivery_repo.minute_bars(
                    s, "NIFTY", opened - 2 * MINUTE, close + 2 * MINUTE, delay
                )
            for sym in c.symbols:
                d = reading(v, sym)["direction"]
                if not d:
                    continue
                bars = await delivery_repo.minute_bars(s, sym, t0 - 3 * MINUTE, horizon + 2 * MINUTE, delay)
                ev = Event(v.event_type, v.source_tier, sym, d, t0)
                m = measure(ev, bars, nifty_cache[t0.date()], ac.delays_s, horizon)
                if m is None:
                    skipped += 1
                    continue
                results.append((ev, m))
        delays = await trader_delays(s)
    cells = aggregate(results, ac.delays_s)
    async with sessions.begin() as s:
        await s.execute(delete(AlphaDecayResult).where(AlphaDecayResult.month == month))
        for r in cells:
            s.add(AlphaDecayResult(run_date=now, month=month, **r))
    return {"month": month, "events": len(results), "skipped": skipped, "cells": len(cells)} | _verdict(
        cfg, cells, delays
    )


def _verdict(cfg: AppConfig, cells: list[dict], delays: list[float]) -> dict:
    ac = cfg.evaluation.alpha_decay
    measured = p75(delays) if len(delays) >= ac.min_fills else None
    used = measured if measured is not None else ac.assumed_total_delay_s
    return {
        "p75_delay_s": used,
        "delay_source": "measured" if measured is not None else "assumed",
        "fills": len(delays),
        "too_fast": too_fast(cells, used, ac.min_events, ac.too_fast_share),
        "excluded_now": list(cfg.strategy.excluded_event_types),
    }


async def alpha_report(s: AsyncSession, cfg: AppConfig, month: str | None) -> dict:
    if month is None:
        month = await s.scalar(select(func.max(AlphaDecayResult.month)))
        if month is None:
            return {"month": None, "rows": [], "run_date": None} | _verdict(cfg, [], await trader_delays(s))
    rows = (await s.scalars(select(AlphaDecayResult).where(AlphaDecayResult.month == month))).all()
    keys = ("event_type", "source_tier", "entry_delay_s", "n_events", "mean_abnormal_pct", "mean_total_pct",
            "share_of_move_left")  # fmt: skip
    cells = [{k: getattr(r, k) for k in keys} for r in rows]
    run = max((r.run_date for r in rows), default=None)
    return {"month": month, "rows": cells, "run_date": run} | _verdict(cfg, cells, await trader_delays(s))


async def months_studied(s: AsyncSession) -> set[str]:
    return set((await s.scalars(select(AlphaDecayResult.month).distinct())).all())
