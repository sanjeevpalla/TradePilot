"""Writes ops/grafana/dashboards/tradepilot.json (HLD §10). Run after changing the panels:

uv run python scripts/build_grafana_dashboard.py
"""

from __future__ import annotations

import json
from pathlib import Path

PROM = {"type": "prometheus", "uid": "prometheus"}
DB = {"type": "grafana-postgresql-datasource", "uid": "tradepilot-db"}
_id = 0


def _next() -> int:
    global _id
    _id += 1
    return _id


def prom(expr: str, legend: str = "", instant: bool = False) -> dict:
    return {"datasource": PROM, "expr": expr, "legendFormat": legend, "instant": instant, "refId": "A"}


def sql(q: str, fmt: str = "table") -> dict:
    return {
        "datasource": DB,
        "rawSql": q,
        "format": fmt,
        "rawQuery": True,
        "editorMode": "code",
        "refId": "A",
    }


def panel(kind: str, title: str, x: int, y: int, w: int, h: int, targets: list[dict], **kw) -> dict:
    p = {"id": _next(), "type": kind, "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "datasource": targets[0]["datasource"], "targets": targets}  # fmt: skip
    p.update(kw)
    return p


def flag(title: str, expr: str, x: int, good: int, good_text: str, bad_text: str) -> dict:
    """A 1/0 state as a stat: green for the good value, red otherwise, with words instead of numbers."""
    bad = 1 - good
    return panel(
        "stat", title, x, 0, 3, 4, [prom(expr, instant=True)],
        fieldConfig={"defaults": {
            "mappings": [{"type": "value", "options": {
                str(good): {"text": good_text, "color": "green"},
                str(bad): {"text": bad_text, "color": "red"}}}],
            "color": {"mode": "thresholds"},
            "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}]},
        }},
        options={"colorMode": "background", "graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]}},
    )  # fmt: skip


def seconds_stat(title: str, expr: str, x: int, warn: float, crit: float) -> dict:
    return panel(
        "stat", title, x, 0, 3, 4, [prom(expr, instant=True)],
        fieldConfig={"defaults": {"unit": "s", "color": {"mode": "thresholds"}, "thresholds": {
            "mode": "absolute",
            "steps": [{"color": "green", "value": None}, {"color": "orange", "value": warn},
                      {"color": "red", "value": crit}]}}},
        options={"colorMode": "value", "graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]}},
    )  # fmt: skip


def build() -> dict:
    panels = [
        flag("Live feed", "tp_feed_up", 0, 1, "up", "down"),
        flag("Kite session", "tp_kite_session_valid", 3, 1, "valid", "log in"),
        flag("Guard", "tp_guard_paused", 6, 0, "cards on", "paused"),
        flag("Kill switch", "tp_kill_switch_paused", 9, 0, "off", "paused"),
        seconds_stat("Last candle", "tp_last_candle_age_seconds", 12, 120, 180),
        seconds_stat("Clock offset", "abs(tp_clock_offset_seconds)", 15, 0.5, 1),
        flag("Backup", "tp_backup_ok", 18, 1, "ok", "stale"),
        panel(
            "stat",
            "Cards today",
            21,
            0,
            3,
            4,
            [prom("sum(tp_cards_today)", instant=True)],
            options={"graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]}},
        ),
        # -- pipeline and latency --------------------------------------------------------------------------
        panel(
            "timeseries",
            "Pipeline run duration today (ms)",
            0,
            4,
            8,
            8,
            [
                prom('tp_pipeline_duration_ms{quantile="0.5"}', "p50"),
                prom('tp_pipeline_duration_ms{quantile="0.95"}', "p95") | {"refId": "B"},
            ],
            fieldConfig={"defaults": {"unit": "ms"}},
        ),
        panel(
            "bargauge",
            "Stage p95 over the last day (s)",
            8,
            4,
            8,
            8,
            [prom("tp_latency_stage_p95_seconds", "{{stage}}", instant=True)],
            fieldConfig={"defaults": {"unit": "s", "min": 0}},
            options={"orientation": "horizontal", "displayMode": "basic"},
        ),
        panel(
            "bargauge",
            "Worker heartbeat age (s)",
            16,
            4,
            8,
            8,
            [prom("tp_worker_heartbeat_age_seconds", "{{worker}}", instant=True)],
            fieldConfig={
                "defaults": {
                    "unit": "s",
                    "min": 0,
                    "thresholds": {
                        "mode": "absolute",
                        "steps": [{"color": "green", "value": None}, {"color": "red", "value": 180}],
                    },
                }
            },
            options={"orientation": "horizontal", "displayMode": "basic"},
        ),
        # -- sources ---------------------------------------------------------------------------------------
        panel(
            "table",
            "Sources not ok",
            0,
            12,
            12,
            8,
            [
                prom('tp_source_status{status=~"failing|stale|unknown"} == 1', instant=True)
                | {"format": "table"}
            ],
            transformations=[
                {
                    "id": "organize",
                    "options": {
                        "excludeByName": {
                            "Time": True,
                            "Value": True,
                            "__name__": True,
                            "job": True,
                            "instance": True,
                        }
                    },
                }
            ],
        ),
        panel(
            "timeseries",
            "Seconds since last good poll (news sources)",
            12,
            12,
            12,
            8,
            [prom('tp_source_last_ok_age_seconds{kind!~"exchange|derivatives|macro"}', "{{source}}")],
            fieldConfig={"defaults": {"unit": "s"}},
        ),
        # -- LLM -------------------------------------------------------------------------------------------
        panel(
            "timeseries",
            "LLM calls in 24 h by task and status",
            0,
            20,
            8,
            8,
            [prom("tp_llm_calls_24h", "{{task}} {{status}}")],
        ),
        panel(
            "bargauge",
            "LLM cost in 24 h (USD)",
            8,
            20,
            8,
            8,
            [prom("tp_llm_cost_usd_24h", "{{task}}", instant=True)],
            fieldConfig={"defaults": {"unit": "currencyUSD", "min": 0}},
            options={"orientation": "horizontal", "displayMode": "basic"},
        ),
        panel(
            "bargauge",
            "LLM p95 latency in 24 h (ms)",
            16,
            20,
            8,
            8,
            [prom('tp_llm_latency_p95_ms_24h{status="ok"}', "{{task}}", instant=True)],
            fieldConfig={"defaults": {"unit": "ms", "min": 0}},
            options={"orientation": "horizontal", "displayMode": "basic"},
        ),
        # -- traces from Postgres --------------------------------------------------------------------------
        panel(
            "table",
            "Recent LLM calls (llm_call)",
            0,
            28,
            24,
            9,
            [
                sql(
                    "SELECT ts AS time, task, model, prompt_version, status, latency_ms, "
                    "input_tokens, output_tokens, "
                    "round(cost_usd::numeric, 5) AS cost_usd, left(coalesce(error, ''), 120) AS error "
                    "FROM llm_call WHERE $__timeFilter(ts) ORDER BY ts DESC LIMIT 200"
                )
            ],
        ),
        panel(
            "table",
            "Live pipeline runs",
            0,
            37,
            12,
            9,
            [
                sql(
                    "SELECT ts AS time, id, trigger, status, candidates, cards, duration_ms, "
                    "market->>'guard' AS guard, left(coalesce(error, ''), 120) AS error "
                    "FROM pipeline_run WHERE replay_id IS NULL AND $__timeFilter(ts) "
                    "ORDER BY id DESC LIMIT 200"
                )
            ],
        ),
        panel(
            "table",
            "Live trade cards",
            12,
            37,
            12,
            9,
            [
                sql(
                    "SELECT sent_at AS time, id, symbol, "
                    "CASE direction WHEN 1 THEN 'long' ELSE 'short' END AS side, "
                    "setup, conviction, status, theoretical_r FROM trade_card "
                    "WHERE replay_id IS NULL AND $__timeFilter(approved_at) ORDER BY id DESC LIMIT 200"
                )
            ],
        ),
    ]
    return {
        "uid": "tradepilot", "title": "TradePilot", "tags": ["tradepilot"], "timezone": "Asia/Kolkata",
        "schemaVersion": 39, "version": 1, "refresh": "30s", "time": {"from": "now-24h", "to": "now"},
        "panels": panels,
    }  # fmt: skip


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "ops" / "grafana" / "dashboards" / "tradepilot.json"
    out.write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out}")
