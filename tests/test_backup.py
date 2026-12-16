"""Nightly backup: schedule, rotation (scripts/pg_backup.py) and the status the dashboard shows."""

from __future__ import annotations

import importlib.util
import json
import time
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


# -- off-site copy -------------------------------------------------------------------------------------


class FakeRclone:
    """An rclone stand-in over an in-memory remote: {name: bytes}."""

    def __init__(self, pgb):
        self.pgb = pgb
        self.remote: dict[str, bytes] = {}
        self.calls: list[tuple[str, ...]] = []
        self.fail: set[str] = set()  # sub-commands that fail
        self.corrupt = False
        self.missing = True  # rclone makes the folder at the first upload; until then lsf exits 3

    def __call__(self, *args: str):
        self.calls.append(args)
        cmd, rest = args[0], [a for a in args[1:] if not a.startswith("--")]
        if cmd in self.fail:
            return self._r(1, err=f"{cmd}: googleapi: Error 403: rate limit")
        prefix = self.pgb.REMOTE
        if cmd == "lsf":
            if self.missing and not self.remote:
                return self._r(3, err="directory not found")
            return self._r(0, out="\n".join(self.remote))
        if cmd == "copyto":
            src, dst = args[-2], args[-1]
            data = (self.pgb.DIR / src.rsplit("/", 1)[-1]).read_bytes() if not src.startswith(prefix) else b""
            self.remote[dst.removeprefix(prefix)] = b"bad" if self.corrupt else data
            self.missing = False
            return self._r(0)
        if cmd == "cryptcheck":
            name = args[args.index("--include") + 1]
            same = self.remote.get(name) == (self.pgb.DIR / name).read_bytes()
            return self._r(0 if same else 1, err="" if same else "1 differences found")
        if cmd == "deletefile":
            self.remote.pop(rest[0].removeprefix(prefix), None)
            return self._r(0)
        raise AssertionError(args)

    @staticmethod
    def _r(code: int, out: str = "", err: str = ""):
        import subprocess

        return subprocess.CompletedProcess([], code, out, err)


@pytest.fixture
def off(pgb, tmp_path, monkeypatch):
    conf = tmp_path / "rclone.conf"
    conf.write_text("[tpbackup]\ntype = crypt\n")
    monkeypatch.setattr(pgb, "RCLONE_CONFIG", conf)
    monkeypatch.setattr(pgb, "OFF_KEEP_DAILY", 2)
    monkeypatch.setattr(pgb, "OFF_KEEP_MONTHLY", 2)
    fake = FakeRclone(pgb)
    monkeypatch.setattr(pgb, "rclone", fake)
    return fake


def _dump(tmp_path, d: date, body: bytes = b"dump") -> str:
    name = f"tradepilot_{d:%Y%m%d}_0130.dump"
    (tmp_path / name).write_bytes(body + name.encode())
    return name


def test_keep_set_daily_plus_monthly(pgb):
    names = [f"tradepilot_202612{d:02d}_0130.dump" for d in range(1, 6)] + [
        "tradepilot_20261015_0130.dump",
        "tradepilot_20261020_0130.dump",
        "notes.txt",
    ]
    assert pgb.keep_set(names, 2, 2) == {
        "tradepilot_20261205_0130.dump",
        "tradepilot_20261204_0130.dump",
        "tradepilot_20261020_0130.dump",
    }


def test_offsite_copies_checks_and_rotates(pgb, off, tmp_path):
    off.remote = {f"tradepilot_202612{d:02d}_0130.dump": b"old" for d in (1, 2, 3)}
    name = _dump(tmp_path, date(2026, 12, 4))
    pgb.write_status(status="ok", file=name)
    assert pgb.offsite()
    # newest 2 plus December's newest (already in): the 1st and 2nd go
    assert sorted(off.remote) == ["tradepilot_20261203_0130.dump", name]
    o = json.loads((tmp_path / "status.json").read_text())["offsite"]
    assert o["status"] == "ok" and o["file"] == name and o["kept"] == 2 and o["failures"] == 0
    assert o["last_ok_at"] == datetime(2026, 12, 4, 1, 30, tzinfo=IST).isoformat()
    # the backup's own result keeps the off-site one
    pgb.write_status(status="ok", file=name)
    assert json.loads((tmp_path / "status.json").read_text())["offsite"]["file"] == name
    # already there: no second upload
    off.calls.clear()
    assert pgb.offsite()
    assert not any(c[0] == "copyto" for c in off.calls)


def test_offsite_failure_counts_and_bad_copy_is_removed(pgb, off, tmp_path):
    name = _dump(tmp_path, date(2026, 12, 4))
    off.corrupt = True
    assert not pgb.offsite()
    o = pgb.read_status()["offsite"]
    assert o["status"] == "failed" and "differs" in o["error"] and o["failures"] == 1
    assert name not in off.remote  # a copy that does not match is deleted
    off.corrupt = False
    off.fail = {"lsf"}
    assert not pgb.offsite()
    o = pgb.read_status()["offsite"]
    assert o["failures"] == 2 and "cannot list" in o["error"]
    off.fail = set()
    assert pgb.offsite() and pgb.read_status()["offsite"]["failures"] == 0


def test_offsite_off_without_config_and_due(pgb, off, tmp_path, monkeypatch):
    now = datetime(2026, 12, 4, 2, 0, tzinfo=UTC)
    name = _dump(tmp_path, date(2026, 12, 4))
    assert pgb.offsite_due(now)  # never copied
    assert pgb.offsite()
    assert not pgb.offsite_due(now)  # the newest dump is off-site
    newer = _dump(tmp_path, date(2026, 12, 5))
    assert pgb.offsite_due(now)
    off.fail = {"copyto"}
    assert not pgb.offsite()
    at = datetime.fromisoformat(pgb.read_status()["offsite"]["attempted_at"])
    assert not pgb.offsite_due(at + timedelta(minutes=10))  # retried after 30 min
    assert pgb.offsite_due(at + timedelta(minutes=31))
    assert newer != name
    monkeypatch.setattr(pgb, "RCLONE_CONFIG", tmp_path / "nope.conf")
    assert pgb.offsite_due(now)  # set-up removed: record it once
    assert pgb.offsite() and pgb.read_status()["offsite"]["status"] == "off"
    assert not pgb.offsite_due(now)


def test_backup_status_offsite_and_alerts(tmp_path):
    from app.delivery import alerts

    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    ok = {"status": "ok", "last_ok_at": (now - timedelta(hours=10)).isoformat(), "file": "f", "size_bytes": 9}
    assert backup_status(_settings(tmp_path, ok), now)["offsite"]["status"] == "unknown"
    o = {"status": "ok", "last_ok_at": (now - timedelta(hours=10)).isoformat(), "file": "f", "kept": 3}
    got = backup_status(_settings(tmp_path, dict(ok, offsite=o)), now)
    assert got["offsite"]["status"] == "ok" and got["offsite"]["kept"] == 3
    assert alerts.backup_problems(got) == {}
    stale = dict(o, last_ok_at=(now - timedelta(hours=30)).isoformat())
    got = backup_status(_settings(tmp_path, dict(ok, offsite=stale)), now)
    assert got["offsite"]["status"] == "stale"
    assert "stale" in alerts.backup_problems(got)["backup:offsite"]
    once = dict(o, status="failed", error="upload failed: <403>", failures=1)
    got = backup_status(_settings(tmp_path, dict(ok, offsite=once)), now)
    assert alerts.backup_problems(got) == {}  # retried once before alerting
    twice = dict(once, failures=2)
    msg = alerts.backup_problems(backup_status(_settings(tmp_path, dict(ok, offsite=twice)), now))
    assert "failed" in msg["backup:offsite"] and "&lt;403&gt;" in msg["backup:offsite"]
    off = backup_status(_settings(tmp_path, dict(ok, offsite={"status": "off"})), now)
    assert off["offsite"]["status"] == "off" and alerts.backup_problems(off) == {}


def test_offsite_one_at_a_time(pgb, off, tmp_path):
    _dump(tmp_path, date(2026, 12, 4))
    (tmp_path / "offsite.lock").write_text("1")  # another container is copying
    assert pgb.offsite() and not off.calls and "offsite" not in pgb.read_status()
    import os

    old = time.time() - pgb.LOCK_STALE_S - 60
    os.utime(tmp_path / "offsite.lock", (old, old))  # left by a stopped container
    assert pgb.offsite() and pgb.read_status()["offsite"]["status"] == "ok"
    assert not (tmp_path / "offsite.lock").exists()
