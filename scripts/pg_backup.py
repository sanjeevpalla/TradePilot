"""Nightly Postgres backup for TradePilot (HLD §13). Runs in the ``backup`` container, which uses the
database's own image, so pg_dump / pg_restore match the server (PostgreSQL 16 + TimescaleDB).

  python3 pg_backup.py            # service: back up at TP_BACKUP_AT (IST) every night
  python3 pg_backup.py now        # one backup now
  python3 pg_backup.py restore FILE [--into DB] [--replace]
                                  # restore a dump into DB (default: tradepilot_restore, a scratch copy);
                                  # --replace restores over the live database (stop ingestor and api first)

Each backup is a compressed custom-format dump, checked by reading its table of contents back, written
under a temporary name and renamed only when complete. Kept: the newest TP_BACKUP_KEEP_DAILY dumps plus the
newest dump of each of the last TP_BACKUP_KEEP_MONTHLY months. ``status.json`` in the backup folder holds
the last result; the dashboard reads it. If the PC was off at backup time, the backup runs at start.

Standard library only, Python 3.10: the database image has python3 but no project dependencies.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc  # noqa: UP017 (the database image runs Python 3.10, which has no datetime.UTC)
IST = timezone(timedelta(hours=5, minutes=30))
DIR = Path(os.environ.get("TP_BACKUP_DIR_IN_CONTAINER", "/backups"))
DB = os.environ.get("PGDATABASE", "tradepilot")
AT = os.environ.get("TP_BACKUP_AT", "01:30")
KEEP_DAILY = int(os.environ.get("TP_BACKUP_KEEP_DAILY", "14"))
KEEP_MONTHLY = int(os.environ.get("TP_BACKUP_KEEP_MONTHLY", "6"))
RETRY_S = 1800
NAME = re.compile(r"^tradepilot_(\d{8})_(\d{4})\.dump$")


def log(msg: str, **extra) -> None:
    print(json.dumps({"ts": datetime.now(UTC).isoformat(), "msg": msg, **extra}), flush=True)


def dumps() -> list[Path]:
    """Complete backups, newest first."""
    return sorted((p for p in DIR.glob("tradepilot_*.dump") if NAME.match(p.name)), reverse=True)


def stamp_of(p: Path) -> datetime:
    m = NAME.match(p.name)
    assert m
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M").replace(tzinfo=IST)


def write_status(**status) -> None:
    tmp = DIR / "status.json.tmp"
    tmp.write_text(json.dumps(status, indent=1))
    tmp.replace(DIR / "status.json")


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def rotate() -> list[str]:
    """Keep the newest KEEP_DAILY dumps and the newest dump of each of the last KEEP_MONTHLY months."""
    all_ = dumps()
    keep = set(all_[:KEEP_DAILY])
    months: dict[str, Path] = {}
    for p in all_:  # newest first: the first seen per month is that month's newest
        months.setdefault(stamp_of(p).strftime("%Y-%m"), p)
    keep |= set(sorted(months.values(), reverse=True)[:KEEP_MONTHLY])
    removed = []
    for p in all_:
        if p not in keep:
            p.unlink()
            removed.append(p.name)
    return removed


def backup() -> bool:
    DIR.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    name = f"tradepilot_{started.astimezone(IST):%Y%m%d_%H%M}.dump"
    tmp = DIR / (name + ".partial")
    t0 = time.monotonic()
    res = run(["pg_dump", "--format=custom", "--compress=6", "--file", str(tmp), DB])
    error = None
    if res.returncode != 0:
        error = f"pg_dump failed: {res.stderr.strip()[-500:]}"
    else:
        check = run(["pg_restore", "--list", str(tmp)])  # reads the whole table of contents back
        if check.returncode != 0 or "TABLE DATA" not in check.stdout:
            error = f"dump unreadable: {check.stderr.strip()[-500:]}"
    if error:
        tmp.unlink(missing_ok=True)
        last = dumps()
        write_status(
            status="failed",
            error=error,
            attempted_at=started.isoformat(),
            last_ok_at=stamp_of(last[0]).isoformat() if last else None,
            file=last[0].name if last else None,
            size_bytes=last[0].stat().st_size if last else None,
        )
        log("backup failed", error=error)
        return False
    final = DIR / name
    tmp.replace(final)
    removed = rotate()
    seconds = round(time.monotonic() - t0, 1)
    write_status(
        status="ok",
        error=None,
        attempted_at=started.isoformat(),
        last_ok_at=started.isoformat(),
        file=name,
        size_bytes=final.stat().st_size,
        seconds=seconds,
        kept=len(dumps()),
    )
    log("backup done", file=name, size_bytes=final.stat().st_size, seconds=seconds, removed=removed)
    return True


def wait_for_db(limit_s: float = 600) -> None:
    """Wait (up to ``limit_s``) until Postgres accepts connections."""
    t0 = time.monotonic()
    while run(["pg_isready", "-q"]).returncode != 0 and time.monotonic() - t0 < limit_s:
        time.sleep(5)


def next_run(now: datetime) -> datetime:
    hh, mm = (int(x) for x in AT.split(":"))
    local = now.astimezone(IST)
    t = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return t if t > local else t + timedelta(days=1)


def serve() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    for p in DIR.glob("*.partial"):  # left by a power cut mid-backup
        p.unlink()
    last = dumps()
    if not last or datetime.now(UTC) - stamp_of(last[0]) > timedelta(hours=24):
        log("no backup in the last 24 h; backing up now")
        wait_for_db()  # after a reboot Docker starts every container at once, ignoring depends_on
        while not backup():
            time.sleep(RETRY_S)
    while True:
        due = next_run(datetime.now(UTC))
        log("next backup", at=due.isoformat())
        while (wait := (due - datetime.now(UTC)).total_seconds()) > 0:
            time.sleep(min(wait, 300))
        while not backup():
            time.sleep(RETRY_S)


def restore(args: list[str]) -> int:
    if not args:
        print(__doc__)
        return 2
    path = Path(args[0]) if "/" in args[0] else DIR / args[0]
    target = args[args.index("--into") + 1] if "--into" in args else "tradepilot_restore"
    replace = "--replace" in args
    if target == DB and not replace:
        print(f"Refusing to restore over the live database {DB}; add --replace (stop ingestor and api).")
        return 2
    if not path.exists():
        print(f"No such backup: {path}")
        return 2
    admin = ["psql", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c"]
    for sql in (f'DROP DATABASE IF EXISTS "{target}" WITH (FORCE)', f'CREATE DATABASE "{target}"'):
        if (r := run([*admin, sql])).returncode != 0:
            print(r.stderr)
            return 1
    into = ["psql", "-v", "ON_ERROR_STOP=1", "-d", target, "-c"]
    run([*into, "CREATE EXTENSION IF NOT EXISTS timescaledb"])
    run([*into, "SELECT timescaledb_pre_restore()"])
    r = run(["pg_restore", "--no-owner", "--dbname", target, str(path)])
    run([*into, "SELECT timescaledb_post_restore()"])
    if r.returncode != 0:
        # pg_restore reports harmless "already exists" errors for extensions; show them, judge by the data
        print(r.stderr.strip()[-2000:])
    counts = run(["psql", "-At", "-d", target, "-c", "SELECT count(*) FROM news_item"])
    print(f"Restored {path.name} into {target}: news_item rows = {counts.stdout.strip() or '?'}")
    return 0 if counts.returncode == 0 else 1


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "serve":
        serve()
        return 0
    if cmd == "now":
        return 0 if backup() else 1
    if cmd == "restore":
        return restore(sys.argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
