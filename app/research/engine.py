"""Researcher (HLD §5.3, §5.3.1; Spec v2 §7.1–7.4).

For each cluster whose latest version is not yet assessed (``event_cluster.research_pending``):

1. FinBERT first pass on every source item's text (nlp-service).
2. ``extract_event`` (LLM): direction per symbol, magnitude, facts, and the event type unless a filing rule
   fixed it. Routine event types skip the LLM (direction 0). Without an LLM answer, FinBERT's direction is
   used and the evidence grade is capped at B (conviction Medium, HLD §9.2).
3. Fact check: each fact's numbers must appear in a source item; failing facts are dropped and counted.
   Fact Merge (``merge_facts``, HLD §5.2) on a cluster with several independent sources, when the reading
   adds facts the last merge did not have: one canonical headline and the facts, each with the reports that
   state it, duplicates merged and conflicting figures marked. Each merged fact must be grounded in its own
   reports. Without an answer the extracted facts are kept (sources attached, not merged) and the merge is
   tried again on the next update; with no new facts the last merge is kept.
4. Novelty: an earlier cluster on the same ticker with the same event type within the window -> repeat.
5. Evidence grade in code (``evidence.py``).

The result is a new cluster version with stage ``research``, appended only if no newer gatekeeper version
arrived in the meantime (otherwise the cluster stays pending and is assessed again). S itself is not stored:
it decays, so it is computed at read time from these versions (``service.sentiment_as_of``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from datetime import date, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import AppConfig
from app.db.models import EventCluster, EventClusterVersion, NewsItem
from app.db.repos import clusters as repo
from app.db.repos import market as market_repo
from app.db.repos import results as results_repo
from app.gatekeeper.engine import ATTACHED_KINDS, SOURCE_KINDS
from app.gatekeeper.text import embed_text, strip_filing_lead
from app.llm.client import LlmClient
from app.llm.grounding import grounded, numbers
from app.llm.tasks import DIRECTION, EventReading, Report, extract_event, merge_facts
from app.nlp.client import EmbedderUnavailable, SentimentModel
from app.research.evidence import CalibrationTable, EvidenceInput, agreement_key, grade
from app.research.xbrl import summarize as xbrl_summary

log = logging.getLogger("app.research")

STREAM = "clusters.assessed"
NO_NOVELTY_TYPES = ("other", "sector_macro", "routine", "social")  # a second one is not a repeat


def finbert_direction(probs: list[dict[str, float]], min_margin: float) -> tuple[int, float]:
    """Mean P(positive) - P(negative) over the items; a direction only beyond ``min_margin``."""
    if not probs:
        return 0, 0.0
    margin = sum(p.get("positive", 0) - p.get("negative", 0) for p in probs) / len(probs)
    if margin >= min_margin:
        return 1, round(margin, 4)
    if margin <= -min_margin:
        return -1, round(margin, 4)
    return 0, round(margin, 4)


def report_dates(items: list[NewsItem]) -> list[str]:
    """Each report's publication date as the LLM is shown it (``extract_event`` passes ``published_at``).
    The model sometimes cites it ("per Mint, 2026-12-15"): the grounding check accepts it as a whole."""
    return sorted({i.published_at.isoformat(timespec="minutes")[:10] for i in items if i.published_at})


def _item_text(i: NewsItem, limit: int) -> str:
    body = (i.body or "").strip()
    if i.source_type == "filing" and "|SUBJECT:" in body:
        body = body.split("|SUBJECT:")[0].strip()
    return body[:limit]


def covered_by(fact: str, merged: str) -> bool:
    """A merged fact already says it: all of its numbers are in the merged statement (which may add the
    other reports' figures), or, without numbers, most of its words are."""
    nf = numbers(fact)
    if nf:
        return nf <= numbers(merged)
    wa, wb = set(re.findall(r"[a-z]{3,}", fact.lower())), set(re.findall(r"[a-z]{3,}", merged.lower()))
    return bool(wa) and len(wa & wb) / len(wa) >= 0.6


def is_pre_cutoff(cutoffs: dict[str, date], model: str, first_seen: datetime) -> bool:
    """The news predates the model's training cutoff: it may know the outcome (HLD §5.1.6). A model without
    a known cutoff (say, a server-side fallback) is assumed to know it."""
    cutoff = cutoffs.get(model)
    if cutoff is None:
        log.warning("no training cutoff for model: version flagged pre_cutoff", extra={"model": model})
        return True
    return first_seen.date() <= cutoff


class Researcher:
    def __init__(
        self,
        cfg: AppConfig,
        sessions: async_sessionmaker[AsyncSession],
        sentiment: SentimentModel | None,
        llm: LlmClient | None,
        clock: Clock,
        redis: Redis | None = None,
        *,
        include_test: bool = False,
        stream_maxlen: int = 10_000,
    ):
        self._cfg = cfg
        self._r = cfg.researcher
        self._sessions = sessions
        self._sentiment = sentiment
        self._llm = llm
        self._clock = clock
        self._redis = redis
        self._include_test = include_test
        self._maxlen = stream_maxlen
        self.stats: Counter[str] = Counter()
        self.calibration: CalibrationTable | None = None  # reloaded by the worker from evidence_calibration
        self.calibration_refresh_s = cfg.evaluation.refresh_s

    async def refresh_calibration(self) -> None:
        """Reload the latest evidence calibration table (built from the labelled set, HLD §5.3.1)."""
        from app.evaluation.service import load_calibration

        async with self._sessions() as s:
            self.calibration = await load_calibration(s, self._cfg.evaluation.min_cell_items)

    async def run_batch(self) -> int:
        async with self._sessions() as s:
            ids = await repo.research_pending(s, self._r.batch_size, include_test=self._include_test)
        if not ids:
            return 0
        sem = asyncio.Semaphore(self._r.concurrency)

        async def one(cid: int) -> None:
            async with sem:
                try:
                    await self.assess(cid)
                except EmbedderUnavailable:
                    raise
                except Exception:
                    self.stats["failed"] += 1
                    log.exception("cluster assessment failed", extra={"cluster_id": cid})

        results = await asyncio.gather(*(one(c) for c in ids), return_exceptions=True)
        for r in results:
            if isinstance(r, EmbedderUnavailable):
                raise r
        return len(ids)

    async def assess(self, cluster_id: int) -> int | None:
        """Assess the cluster's latest version; returns the new version number, or None if it was skipped."""
        async with self._sessions() as s:
            cluster = await repo.get_cluster(s, cluster_id)
            if not cluster.research_pending:
                return None
            base = await repo.latest_version(s, cluster_id)
            items = [i for i in await repo.cluster_items(s, cluster_id) if i.dedup_kind in ATTACHED_KINDS]
            names = {i.symbol: i.name for i in await market_repo.instruments(s, cluster.symbols)}
        if base is None:
            return None
        sources = [i for i in items if i.dedup_kind in SOURCE_KINDS] or items
        assessment = await self._assess(cluster, base, sources, names)

        now = self._clock.now()
        async with self._sessions.begin() as s:
            c = await repo.get_cluster(s, cluster_id, for_update=True)
            if c.latest_version != base.version:
                self.stats["superseded"] += 1  # a new source joined meanwhile; stays pending
                return None
            lag = (now - base.available_at).total_seconds()
            avail = (
                base.available_at + timedelta(seconds=self._r.assumed_processing_s)
                if lag > self._r.backlog_after_s
                else max(now, base.available_at)
            )
            # never before the XBRL figures it carries were available (point in time)
            for x in (assessment["evidence"].get("xbrl") or {}).values():
                avail = max(avail, datetime.fromisoformat(x["available_at"]))
            v = await repo.add_version(
                s,
                c,
                available_at=avail,
                credibility_max=base.credibility_max,
                source_tier=base.source_tier,
                source_count=base.source_count,
                item_count=base.item_count,
                item_ids=base.item_ids,
                trigger_item_id=base.trigger_item_id,
                stage="research",
                **assessment,
            )
            c.research_pending = False
            version = v.version
        self.stats["assessed"] += 1
        self.stats[f"grade_{assessment['evidence_grade']}"] += 1
        await self._publish(cluster, version, avail)
        return version

    async def _assess(
        self,
        cluster: EventCluster,
        base: EventClusterVersion,
        items: list[NewsItem],
        names: dict[str, str | None],
    ) -> dict:
        r = self._r
        ev = dict(base.evidence or {})
        for k in repo.ASSESSMENT_EVIDENCE:
            ev.pop(k, None)
        ev.pop("assessed_version", None)
        event_type, origin = base.event_type, base.event_type_origin
        materiality = base.materiality

        # 1. FinBERT first pass
        texts = [
            embed_text(i.headline, names.get(i.symbol or "") if i.symbol else None, i.source_type == "filing")
            for i in items
        ]
        fb_dir, fb_margin, fb_ok = 0, 0.0, False
        if self._sentiment is not None:
            try:
                probs = await self._sentiment.sentiment(texts)
                fb_dir, fb_margin = finbert_direction(probs, r.finbert_min_margin)
                fb_ok = True
            except EmbedderUnavailable as e:
                log.debug("FinBERT unavailable", extra={"error": str(e)})
        ev["finbert"] = {"direction": fb_dir, "margin": fb_margin} if fb_ok else None

        # Results figures from the exchange XBRL (HLD §5.3.1): parsed, not read by the LLM
        symbols = list(cluster.symbols)
        xbrl: dict[str, dict] = {}
        if event_type == results_repo.RESULTS and symbols:
            async with self._sessions() as s:
                for sym in symbols:
                    filed = await results_repo.results_as_of(s, sym, self._clock.now())
                    if (summary := xbrl_summary(filed, cluster.first_seen)) is not None:
                        xbrl[sym] = summary
        if xbrl:
            ev["xbrl"] = {
                k: {f: x for f, x in v.items() if f not in ("text", "facts")} for k, v in xbrl.items()
            }
        xbrl_facts = [f for v in xbrl.values() for f in v["facts"]]

        # 2. LLM extraction
        reading: EventReading | None = None
        llm_info = None
        skip = event_type in r.skip_llm_event_types
        news_reports: list[Report] = []
        if self._llm is not None and self._llm.enabled and not skip:
            reports = [
                Report(
                    i.id,
                    i.publisher or i.source,
                    i.published_at,
                    strip_filing_lead(i.headline) if i.source_type == "filing" else i.headline,
                    _item_text(i, r.max_text_chars),
                )  # fmt: skip
                for i in items[: 6 - len(xbrl)]
            ]
            news_reports = reports
            reports = [
                Report(0, "NSE results XBRL", datetime.fromisoformat(v["filed_at"]),
                       f"{sym} {v['quarter']} results ({v['basis']})", v["text"])
                for sym, v in xbrl.items()
            ] + reports  # fmt: skip
            fixed = event_type if origin == "rule" else None
            res, reading = await extract_event(
                self._llm,
                symbols={s: names.get(s) or s for s in symbols},
                reports=reports,
                fixed_event_type=fixed,
            )
            llm_info = {"status": res.status, "model": res.model, "prompt_version": res.prompt_version,
                        "reused": res.reused}  # fmt: skip
            self.stats[f"llm_{res.status}"] += 1
        ev["llm"] = llm_info
        if reading is None and not fb_ok and not skip:
            # Neither model read it: leave the cluster pending rather than store an uninformed neutral.
            raise EmbedderUnavailable("FinBERT unavailable and no LLM reading")

        # Directions per symbol (MARKET for macro clusters)
        keys = symbols or ["MARKET"]
        if reading is not None:
            got = {d.symbol.upper(): DIRECTION[d.direction] for d in reading.directions}
            single = next(iter(got.values())) if len(got) == 1 else 0
            directions = {k: got.get(k, single) for k in keys}
            if reading.event_type and origin != "rule" and reading.event_type in self._cfg.event_types:
                event_type, origin = reading.event_type, "llm"
                materiality = self._cfg.event_types[event_type].materiality
            if reading.magnitude == "minor":
                materiality = round(materiality * r.minor_factor, 4)
        elif skip:
            directions = dict.fromkeys(keys, 0)
        else:
            directions = dict.fromkeys(keys, fb_dir)
        ev["directions"] = directions
        ev["event_type_origin"] = origin
        values = set(directions.values())
        direction = values.pop() if len(values) == 1 else 0

        # 3. Fact check
        facts, dropped, material_failed = None, 0, False
        if reading is not None:
            src = [f"{i.headline}\n{i.body or ''}" for i in items] + [v["text"] for v in xbrl.values()]
            dates = report_dates(items)
            facts = []
            for f in reading.facts:
                if grounded(f.statement, src, dates):
                    facts.append(f.model_dump())
                else:
                    dropped += 1
                    material_failed |= f.material
            ev["fact_check"] = "material_failed" if material_failed else ("dropped" if dropped else "passed")
        else:
            ev["fact_check"] = None
        headline = None
        if facts is not None and len(news_reports) >= 2 and base.source_count >= r.merge_min_sources:
            headline, facts, m_dropped, m_failed = await self._merge(
                base, news_reports, facts, {s: names.get(s) or s for s in symbols}, ev
            )
            dropped += m_dropped
            material_failed |= m_failed
            if m_dropped:
                ev["fact_check"] = "material_failed" if material_failed else "dropped"
        if xbrl_facts:
            facts = xbrl_facts + (facts or [])
        self.stats["facts_dropped"] += dropped

        # Model agreement (direction, on the clusters where both read one)
        agreement = None
        if reading is not None and fb_ok and not skip:
            agreement = all(d == fb_dir for d in directions.values())

        # 4. Novelty
        novelty = 1.0
        if symbols and event_type not in NO_NOVELTY_TYPES:
            async with self._sessions() as s:
                prior = await repo.earlier_similar(
                    s, cluster.id, symbols, event_type,
                    cluster.first_seen - timedelta(hours=r.novelty_window_h), cluster.first_seen,
                )  # fmt: skip
            if prior is not None:
                novelty = r.repeat_novelty
                ev["novelty_repeat_of"] = prior

        # 5. Evidence grade
        g, acc = grade(
            self._cfg.evidence,
            EvidenceInput(
                source_tier=base.source_tier,
                entity_confidence=ev.get("entity_confidence", "alias"),
                llm_direction=reading is not None,
                model_agreement=agreement,
                facts_dropped=dropped,
                material_fact_failed=material_failed,
                event_type_origin=origin,
            ),
            self.calibration,
        )
        ev["direction_accuracy"] = acc
        hit = (
            self.calibration.lookup(base.source_tier, origin, agreement_key(agreement))
            if self.calibration
            else None
        )
        ev["accuracy_source"] = f"calibrated {hit[1]}" if hit else "provisional"

        pre_cutoff = False
        if reading is not None and llm_info:
            pre_cutoff = is_pre_cutoff(self._cfg.llm.training_cutoff, llm_info["model"], cluster.first_seen)
        merge = ev.get("merge") or {}
        if merge.get("status") == "ok" and not merge.get("reused") and merge.get("model"):
            pre_cutoff |= is_pre_cutoff(self._cfg.llm.training_cutoff, merge["model"], cluster.first_seen)

        return {
            "headline": headline or base.headline,
            "event_type": event_type,
            "event_type_origin": origin,
            "direction": direction,
            "materiality": materiality,
            "novelty": novelty,
            "facts": facts,
            "facts_dropped": dropped,
            "model_agreement": agreement,
            "evidence": ev,
            "evidence_grade": g,
            "pre_cutoff": pre_cutoff,
        }

    async def _merge(
        self,
        base: EventClusterVersion,
        reports: list[Report],
        facts: list[dict],
        symbols: dict[str, str],
        ev: dict,
    ) -> tuple[str | None, list[dict], int, bool]:
        """Fact Merge (HLD §5.2): (canonical headline or None, facts, facts dropped, material fact failed).
        The facts are the merged ones, or the extracted ones when there is no merge."""
        prev = [f for f in (base.facts or []) if f.get("sources") is not None]
        prev_head = (base.evidence or {}).get("merge", {}).get("headline")
        new = [f for f in facts if not any(covered_by(f["statement"], p["statement"]) for p in prev)]
        if not new:
            if prev:  # nothing to add: keep the last merge
                ev["merge"] = dict((base.evidence or {}).get("merge") or {}, kept=True)
                return prev_head, prev, 0, False
            return None, facts, 0, False  # no facts to merge
        candidates = [p["statement"] for p in prev] + [f["statement"] for f in new]
        res, merged = await merge_facts(self._llm, symbols=symbols, reports=reports, facts=candidates)
        info: dict = {"status": res.status, "model": res.model, "prompt_version": res.prompt_version,
                      "reused": res.reused, "new_facts": len(new)}  # fmt: skip
        self.stats[f"merge_{res.status}"] += 1
        if merged is None:  # sources stay attached without merging; tried again on the next update
            ev["merge"] = info
            return None, facts, 0, False
        texts = [f"{x.headline}\n{x.text}" for x in reports]
        dates = sorted({x.published_at.isoformat(timespec="minutes")[:10] for x in reports})
        out: list[dict] = []
        dropped, failed = 0, False
        for f in merged.facts:
            own = [texts[k - 1] for k in f.reports]
            if grounded(f.statement, own, dates):
                out.append({"statement": f.statement, "material": f.material, "conflict": f.conflict,
                            "sources": sorted({reports[k - 1].publisher for k in f.reports})})  # fmt: skip
            else:
                dropped += 1
                failed |= f.material
        headline = merged.headline if merged.headline and grounded(merged.headline, texts, dates) else None
        info |= {"headline": headline, "facts": len(out), "dropped": dropped,
                 "conflicts": sum(1 for f in out if f["conflict"])}  # fmt: skip
        ev["merge"] = info
        if not out:  # nothing survived the check: keep the extracted facts
            return headline, facts, dropped, failed
        return headline, out, dropped, failed

    async def _publish(self, cluster: EventCluster, version: int, avail: datetime) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.xadd(
                STREAM,
                {"cluster_id": cluster.id, "version": version, "scope": cluster.scope,
                 "symbols": ",".join(cluster.symbols), "available_at": avail.isoformat()},
                maxlen=self._maxlen, approximate=True,
            )  # fmt: skip
        except Exception:
            log.warning("clusters.assessed publish failed; the version is stored", exc_info=True)
