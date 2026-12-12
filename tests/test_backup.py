"""Nightly backup: schedule, rotation (scripts/pg_backup.py) and the status the dashboard shows."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.clock import IST
from app.core.config import Settings
from app.ingest.service import backup_status
from tests.conftest import ROOT


@pytest.fixture
def pgb(tmp_path, monkeypatch):
    monkeypatch.setenv("TP_BACKUP_DIR_IN_CONTAINER", str(tmp_path))
    monkeypatch.setenv("TP_BACKUP_KEEP_DAILY", "3")
    monkeypatch.setenv("TP_BACKUP_KEEP_MONTHLY", "2")
    spec = importlib.util.spec_from_file_location("pg_backup", ROOT / "scripts" / "pg_backup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_next_run_is_next_0130_ist(pgb):
    before = datetime(2026, 12, 13, 1, 0, tzinfo=IST)
    after = datetime(2026, 12, 13, 2, 0, tzinfo=IST)
    assert pgb.next_run(before) == datetime(2026, 12, 13, 1, 30, tzinfo=IST)
    assert pgb.next_run(after) == datetime(2026, 12, 14, 1, 30, tzinfo=IST)


def test_rotation_keeps_newest_daily_and_one_per_month(pgb, tmp_path):
    days = [date(2026, 10, 30), date(2026, 11, 5), date(2026, 11, 20)]
    days += [date(2026, 12, d) for d in range(1, 8)]
    for d in days:
        (tmp_path / f"tradepilot_{d:%Y%m%d}_0130.dump").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not a backup")
    pgb.rotate()
    kept = sorted(p.name for p in tmp_path.glob("tradepilot_*.dump"))
    # newest 3 daily + newest of each of the last 2 months (Dec is already among the daily ones)
    assert kept == [
        "tradepilot_20261120_0130.dump",
        "tradepilot_20261205_0130.dump",
        "tradepilot_20261206_0130.dump",
        "tradepilot_20261207_0130.dump",
    ]
    assert (tmp_path / "notes.txt").exists()


def _settings(tmp_path, status: dict | None) -> Settings:
    path = tmp_path / "status.json"
    if status is not None:
        path.write_text(json.dumps(status))
    return Settings(backup_status_path=path)


def test_backup_status_ok_stale_failed_unknown(tmp_path):
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    ok = {"status": "ok", "last_ok_at": (now - timedelta(hours=10)).isoformat(), "file": "f", "size_bytes": 9}
    assert backup_status(_settings(tmp_path, ok), now)["status"] == "ok"
    old = dict(ok, last_ok_at=(now - timedelta(hours=30)).isoformat())
    assert backup_status(_settings(tmp_path, old), now)["status"] == "stale"
    failed = dict(ok, status="failed", error="pg_dump failed: disk full")
    got = backup_status(_settings(tmp_path, failed), now)
    assert got["status"] == "failed" and got["error"].startswith("pg_dump failed")
    (tmp_path / "status.json").unlink()
    assert backup_status(_settings(tmp_path, None), now)["status"] == "unknown"
