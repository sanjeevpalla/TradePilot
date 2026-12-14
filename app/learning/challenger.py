"""Champion and challenger (HLD §10.3): propose, compare on paired replays, approve, reject, roll back.

A proposal (manual, or from the quarterly re-fit) is a full set of learned overrides over the YAML file.
It is replayed next to the champion on the same recorded days; when both replays finish it is judged after
costs. Only an eligible challenger can be approved, and only by the trader; approval makes it the champion,
which the strategy worker picks up at its next pipeline run. Any earlier champion, or the file itself, can
be restored with one action.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig, ChallengerConfig, LoadedConfig
from app.db.models import ModelVersion
from app.db.repos import learning as repo
from app.db.repos import metrics as metrics_repo
from app.db.repos import reference as ref_repo
from app.db.repos import settings as settings_repo
from app.ingest.calendar import TradingCalendar
from app.learning import overrides as ov
from app.metrics import service as metrics

log = logging.getLogger("app.learning")


class ProposalError(ValueError):
    """A proposal or decision that the rules do not allow (shown to the trader as is)."""


@dataclass(frozen=True)
class Effective:
    cfg: AppConfig
    version: str
    overrides: dict  # trader settings and the champion's learned values, as run
    champion_id: int | None


def _settings(overrides: dict) -> dict:
    return {k: v for k, v in overrides.items() if k in ov.SETTINGS}


async def effective(s: AsyncSession, base: AppConfig, base_version: str) -> Effective:
    """The config the pipeline runs with: the file plus the trader's settings and the champion's overrides
    (disjoint keys). When they no longer apply (the file changed under them), the champion alone, then the
    settings alone, then the file, loudly."""
    settings = await settings_repo.current(s)
    ch = await repo.champion(s)
    champ = ov.learnable_part(ch.overrides or {}) if ch else {}
    cid = ch.id if ch else None
    for o, c in ((settings | champ, cid), (champ, cid), (settings, None)):
        o = dict(sorted(o.items()))
        if not o:
            break
        try:
            return Effective(ov.apply(base, o), ov.effective_version(base_version, o), o, c)
        except ValueError as e:
            log.error(
                "overrides no longer apply", extra={"model_version": c, "keys": list(o), "error": str(e)}
            )
    return Effective(base, base_version, {}, cid if not champ else None)


async def ensure_version(s: AsyncSession, loaded: LoadedConfig, overrides: dict) -> str:
    version = ov.effective_version(loaded.version, overrides)
    await ref_repo.ensure_config_version(s, version, ov.effective_text(loaded.text, overrides))
    return version


def default_period(calendar: TradingCalendar, today: date, days: int) -> tuple[date, date]:
    """The last ``days`` trading days before today."""
    out: list[date] = []
    d = today - timedelta(days=1)
    while len(out) < days and (today - d).days < 400:
        if calendar.is_trading_day(d):
            out.append(d)
        d -= timedelta(days=1)
    if not out:
        raise ProposalError("no recorded trading days to replay")
    return out[-1], out[0]


async def propose(
    s: AsyncSession, loaded: LoadedConfig, changes: dict, reason: str, source: str, start: date, end: date,
    *, trained: tuple[date, date] | None = None, report: dict | None = None,
) -> tuple[ModelVersion, int]:  # fmt: skip
    """New challenger (champion's overrides + ``changes``) and its paired replays; returns (model, run id)."""
    try:
        if bad := [k for k in changes if k not in ov.LEARNABLE]:
            raise ValueError(f"{bad[0]} is not learnable")
        changes = ov.validate(changes)
    except ValueError as e:
        raise ProposalError(str(e)) from e
    if not changes:
        raise ProposalError("a proposal needs at least one change")
    cur = await effective(s, loaded.config, loaded.version)
    full = dict(
        sorted((ov.learnable_part(cur.overrides) | changes).items())
    )  # the model: learned values only
    run_full = dict(sorted((_settings(cur.overrides) | full).items()))  # replayed with today's settings
    try:
        new = ov.apply(loaded.config, run_full)
    except ValueError as e:
        raise ProposalError(str(e)) from e
    if ov.current(new) == ov.current(cur.cfg):
        raise ProposalError("the proposal is the same as the champion")
    lo, hi = trained if trained else (None, None)
    mv = await repo.add_model(
        s, kind="config", overrides=full, base_version=loaded.version, status="challenger", source=source,
        reason=reason, trained_from=lo, trained_to=hi, eval_metrics=report,
    )  # fmt: skip
    note = f"challenger #{mv.id}"
    champ_v = await ensure_version(s, loaded, cur.overrides)
    chall_v = await ensure_version(s, loaded, run_full)
    period = {"start_day": start, "end_day": end}
    a = await metrics_repo.add_replay(s, **period, config_version=champ_v, status="queued",
                                      note=f"{note}: champion", overrides=cur.overrides or None)  # fmt: skip
    b = await metrics_repo.add_replay(s, **period, config_version=chall_v, status="queued",
                                      note=f"{note}: challenger", overrides=run_full)  # fmt: skip
    run = await repo.add_run(s, challenger_id=mv.id, champion_id=cur.champion_id, **period,
                             champion_replay_id=a.id, challenger_replay_id=b.id,
                             status="running")  # fmt: skip
    return mv, run.id


def judge(champ: dict, chall: dict, cc: ChallengerConfig) -> tuple[bool, float | None, list[str]]:
    """HLD §10.3 promotion rules on the two replays' performance (after costs)."""
    reasons: list[str] = []
    ce, he = champ.get("expectancy"), chall.get("expectancy")
    delta = None if he is None else round(he - (ce or 0.0), 4)
    ok = True
    if chall.get("trades", 0) < cc.min_trades:
        ok = False
        reasons.append(f"{chall.get('trades', 0)} entered cards, needs {cc.min_trades}")
    if delta is None or delta < cc.min_delta_r:
        ok = False
        reasons.append(f"expectancy gain {delta if delta is not None else 'n/a'}R, needs {cc.min_delta_r}R")
    else:
        reasons.append(f"expectancy gain {delta:+.2f}R")
    if chall.get("max_drawdown", 0) > champ.get("max_drawdown", 0) + 1e-9:
        ok = False
        reasons.append(
            f"drawdown {chall['max_drawdown']}R is deeper than the champion's {champ.get('max_drawdown', 0)}R"
        )
    else:
        reasons.append("drawdown no deeper than the champion's")
    reasons.append("sentiment accuracy unchanged (config change; FinBERT and prompts are the same)")
    return ok, delta, reasons


async def settle(sessions: async_sessionmaker[AsyncSession], cfg: AppConfig, now: datetime) -> int:
    """Judge every running challenger whose two replays have finished; returns how many were settled."""
    n = 0
    async with sessions() as s:
        runs = await repo.running_runs(s)
    for run in runs:
        async with sessions.begin() as s:
            a = await metrics_repo.get_replay(s, run.champion_replay_id) if run.champion_replay_id else None
            b = (
                await metrics_repo.get_replay(s, run.challenger_replay_id)
                if run.challenger_replay_id
                else None
            )
            row = await s.get(type(run), run.id)
            assert row is not None
            if (
                a is None
                or b is None
                or a.status in ("failed", "cancelled")
                or b.status in ("failed", "cancelled")
            ):
                row.status, row.finished_at, row.eligible = "failed", now, False
                row.reasons = ["a replay was removed, failed or cancelled"]
                n += 1
                continue
            if a.status != "done" or b.status != "done":
                continue
            pa = (await metrics.performance(s, cfg, run.start_day, run.end_day, a.id))["performance"]
            pb = (await metrics.performance(s, cfg, run.start_day, run.end_day, b.id))["performance"]
            pa = {k: v for k, v in pa.items() if k != "equity"}
            pb = {k: v for k, v in pb.items() if k != "equity"}
            ok, delta, reasons = judge(pa, pb, cfg.learning.challenger)
            row.champion_metrics, row.challenger_metrics = pa, pb
            row.delta_r, row.eligible, row.reasons = delta, ok, reasons
            row.status, row.finished_at = "done", now
            n += 1
            log.info("challenger judged", extra={"run_id": run.id, "eligible": ok, "delta_r": delta})
    return n


async def approve(
    s: AsyncSession, loaded: LoadedConfig, model_id: int, note: str, now: datetime
) -> ModelVersion:
    mv = await s.get(ModelVersion, model_id)
    if mv is None:
        raise LookupError("no such proposal")
    if mv.status != "challenger":
        raise ProposalError(f"proposal is {mv.status}, not waiting for a decision")
    run = await repo.latest_run(s, mv.id)
    if run is None or run.status != "done":
        raise ProposalError("its paired replay has not finished")
    if not run.eligible:
        raise ProposalError("it did not pass the promotion rules: " + "; ".join(run.reasons or []))
    try:
        ov.apply(loaded.config, mv.overrides)
    except ValueError as e:
        raise ProposalError(f"no longer applies to the current config file: {e}") from e
    await _crown(s, mv, now, note)
    await ensure_version(s, loaded, await settings_repo.current(s) | mv.overrides)
    return mv


async def _crown(s: AsyncSession, mv: ModelVersion | None, now: datetime, note: str) -> None:
    old = await repo.champion(s)
    if old is not None:
        old.status, old.decided_at = "retired", now
        await s.flush()  # one champion at a time (unique index)
    if mv is not None:
        mv.status, mv.decided_at, mv.decided_note = "champion", now, note


async def reject(s: AsyncSession, model_id: int, note: str, now: datetime) -> ModelVersion:
    mv = await s.get(ModelVersion, model_id)
    if mv is None:
        raise LookupError("no such proposal")
    if mv.status != "challenger":
        raise ProposalError(f"proposal is {mv.status}, not waiting for a decision")
    mv.status, mv.decided_at, mv.decided_note = "rejected", now, note
    return mv


async def restore(
    s: AsyncSession, loaded: LoadedConfig, model_id: int | None, note: str, now: datetime
) -> None:
    """Roll back: make an earlier champion the champion again, or (None) run the config file as is."""
    if model_id is None:
        await _crown(s, None, now, note)
        await ensure_version(s, loaded, await settings_repo.current(s))
        return
    mv = await s.get(ModelVersion, model_id)
    if mv is None:
        raise LookupError("no such version")
    if mv.status != "retired":
        raise ProposalError("only a former champion can be restored")
    try:
        ov.apply(loaded.config, mv.overrides)
    except ValueError as e:
        raise ProposalError(f"no longer applies to the current config file: {e}") from e
    await _crown(s, mv, now, note)
    await ensure_version(s, loaded, await settings_repo.current(s) | mv.overrides)


__all__ = ["Effective", "ProposalError", "approve", "default_period", "effective", "ensure_version", "judge",
           "propose", "reject", "restore", "settle"]  # fmt: skip
