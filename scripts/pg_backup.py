"""Nightly Postgres backup for TradePilot (HLD §13). Runs in the ``backup`` container, which uses the
database's own image, so pg_dump / pg_restore match the server (PostgreSQL 16 + TimescaleDB).

  python3 pg_backup.py            # service: back up at TP_BACKUP_AT (IST) every night
  python3 pg_backup.py now        # one backup now
  python3 pg_backup.py restore FILE [--into DB] [--replace]
                                  # restore a dump into DB (default: tradepilot_restore, a scratch copy);
                                  # --replace restores over the live database (stop ingestor and api first)
  python3 pg_backup.py offsite    # copy the newest dump off-site now
  python3 pg_backup.py offsite-list
  python3 pg_backup.py fetch [FILE]
                                  # download an off-site copy (default: the newest) into the backup folder

Each backup is a compressed custom-format dump, checked by reading its table of contents back, written
under a temporary name and renamed only when complete. Kept: the newest TP_BACKUP_KEEP_DAILY dumps plus the
newest dump of each of the last TP_BACKUP_KEEP_MONTHLY months. ``status.json`` in the backup folder holds
the last result; the dashboard reads it. If the PC was off at backup time, the backup runs at start.

Off-site copy: after each backup the dump is uploaded with rclone to TP_OFFSITE_REMOTE (default
``tpbackup:``, an rclone crypt remote over a Google Drive folder, made by scripts/offsite_setup.ps1), so it
is encrypted before it leaves the PC; ``rclone cryptcheck`` then compares it with the local file. Off-site
keeps the newest TP_OFFSITE_KEEP_DAILY dumps plus one per month for TP_OFFSITE_KEEP_MONTHLY months. With no
rclone.conf the copy is off. A failed copy is retried every 30 min; the result is ``offsite`` in status.json.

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
REMOTE = os.environ.get("TP_OFFSITE_REMOTE", "tpbackup:")
RCLONE_CONFIG = Path(os.environ.get("RCLONE_CONFIG", "/config/rclone/rclone.conf"))
OFF_KEEP_DAILY = int(os.environ.get("TP_OFFSITE_KEEP_DAILY", "30"))
OFF_KEEP_MONTHLY = int(os.environ.get("TP_OFFSITE_KEEP_MONTHLY", "24"))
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


def read_status() -> dict:
    try:
        return json.loads((DIR / "status.json").read_text())
    except (OSError, ValueError):
        return {}


def write_status(**status) -> None:
    """Writes the backup's result; the off-site result is kept unless given."""
    if "offsite" not in status and "offsite" in (old := read_status()):
        status["offsite"] = old["offsite"]
    tmp = DIR / "status.json.tmp"
    tmp.write_text(json.dumps(status, indent=1))
    tmp.replace(DIR / "status.json")


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def keep_set(names: list[str], daily: int, monthly: int) -> set[str]:
    """The newest ``daily`` dump names plus the newest of each of the last ``monthly`` months."""
    all_ = sorted((n for n in names if NAME.match(n)), reverse=True)  # the name sorts by time
    keep = set(all_[:daily])
    months: dict[str, str] = {}
    for n in all_:  # newest first: the first seen per month is that month's newest
        months.setdefault(n[11:17], n)  # tradepilot_YYYYMM...
    return keep | set(sorted(months.values(), reverse=True)[:monthly])


def rotate() -> list[str]:
    """Keep the newest KEEP_DAILY dumps and the newest dump of each of the last KEEP_MONTHLY months."""
    all_ = dumps()
    names = keep_set([p.name for p in all_], KEEP_DAILY, KEEP_MONTHLY)
    keep = {p for p in all_ if p.name in names}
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


# -- off-site copy ----------------------------------------------------------------------------------------


def offsite_enabled() -> bool:
    return bool(REMOTE) and RCLONE_CONFIG.exists()


def rclone(*args: str) -> subprocess.CompletedProcess:
    return run(["rclone", "--config", str(RCLONE_CONFIG), *args])


def tail(text: str, n: int = 300) -> str:
    return " ".join(text.split())[-n:]


def offsite_names() -> list[str]:
    """Dump names off-site, newest first (an empty or missing folder is no dumps)."""
    r = rclone("lsf", "--files-only", REMOTE)
    if r.returncode == 3 or (r.returncode != 0 and "directory not found" in r.stderr):
        return []
    if r.returncode != 0:
        raise RuntimeError(f"cannot list {REMOTE}: {tail(r.stderr)}")
    return sorted((n for n in r.stdout.split() if NAME.match(n)), reverse=True)


def set_offsite(**o) -> None:
    status = read_status()
    status["offsite"] = o
    tmp = DIR / "status.json.tmp"
    tmp.write_text(json.dumps(status, indent=1))
    tmp.replace(DIR / "status.json")


LOCK_STALE_S = 3 * 3600  # a lock older than this was left by a stopped container


def take_lock() -> bool:
    """One off-site copy at a time, across containers (the service and ``offsite`` run by hand)."""
    lock = DIR / "offsite.lock"
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime < LOCK_STALE_S:
                    return False
                lock.unlink()
            except FileNotFoundError:
                pass
            continue
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    return False


def offsite(path: Path | None = None) -> bool:
    """Copies the newest dump (or ``path``) off-site if it is not there yet, checks it, and rotates."""
    prev = read_status().get("offsite") or {}
    if not offsite_enabled():
        if prev.get("status") != "off":
            set_offsite(status="off", remote=REMOTE or None, error=None, last_ok_at=None, file=None)
        return True
    if not take_lock():
        log("off-site copy already running; skipped")
        return True
    try:
        return _offsite(path, prev)
    finally:
        (DIR / "offsite.lock").unlink(missing_ok=True)


def _offsite(path: Path | None, prev: dict) -> bool:
    local = dumps()
    p = path or (local[0] if local else None)
    if p is None:
        return True
    started = datetime.now(UTC)
    t0 = time.monotonic()
    removed: list[str] = []
    try:
        names = offsite_names()
        if p.name not in names:
            r = rclone("copyto", "--retries", "3", "--low-level-retries", "10", str(p), REMOTE + p.name)
            if r.returncode != 0:
                raise RuntimeError(f"upload failed: {tail(r.stderr)}")
            c = rclone("cryptcheck", "--one-way", "--include", p.name, str(p.parent), REMOTE)
            if c.returncode != 0:
                rclone("deletefile", REMOTE + p.name)
                raise RuntimeError(f"off-site copy differs from the dump: {tail(c.stderr)}")
            names = sorted({*names, p.name}, reverse=True)
        keep = keep_set(names, OFF_KEEP_DAILY, OFF_KEEP_MONTHLY)
        for n in names:
            if n not in keep and rclone("deletefile", REMOTE + n).returncode == 0:
                removed.append(n)
    except (RuntimeError, OSError) as e:
        error = str(e)[:500]
        set_offsite(
            status="failed",
            remote=REMOTE,
            error=error,
            attempted_at=started.isoformat(),
            last_ok_at=prev.get("last_ok_at"),
            file=prev.get("file"),
            kept=prev.get("kept"),
            failures=int(prev.get("failures") or 0) + 1,
        )
        log("off-site copy failed", error=error)
        return False
    seconds = round(time.monotonic() - t0, 1)
    set_offsite(
        status="ok",
        remote=REMOTE,
        error=None,
        attempted_at=started.isoformat(),
        last_ok_at=stamp_of(p).isoformat(),  # when the copied dump was taken
        file=p.name,
        kept=len(names) - len(removed),
        failures=0,
        seconds=seconds,
    )
    log("off-site copy done", file=p.name, seconds=seconds, removed=removed)
    return True


def offsite_due(now: datetime) -> bool:
    """The newest dump is not off-site yet (and the last failure is over 30 min old), or set-up changed."""
    o = read_status().get("offsite") or {}
    if not offsite_enabled():
        return o.get("status") != "off"
    local = dumps()
    if not local or (o.get("status") == "ok" and o.get("file") == local[0].name):
        return False
    at = o.get("attempted_at")
    if o.get("status") == "failed" and at:
        return (now - datetime.fromisoformat(at)).total_seconds() >= RETRY_S
    return True


def fetch(args: list[str]) -> int:
    if not offsite_enabled():
        print(f"No off-site copy: {RCLONE_CONFIG} not found (run scripts/offsite_setup.ps1 -Recover).")
        return 2
    try:
        names = offsite_names()
    except RuntimeError as e:
        print(e)
        return 1
    name = args[0] if args else (names[0] if names else None)
    if name is None or name not in names:
        print(f"Not off-site: {name}. Off-site dumps: {', '.join(names) or 'none'}")
        return 2
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = DIR / (name + ".partial")
    r = rclone("copyto", "--retries", "3", REMOTE + name, str(tmp))
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        print(f"download failed: {tail(r.stderr, 1000)}")
        return 1
    tmp.replace(DIR / name)
    print(f"Fetched {name} ({(DIR / name).stat().st_size / 1048576:.1f} MB). Restore it with:")
    print(f"  docker compose run --rm backup restore {name}")
    return 0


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
            if offsite_due(datetime.now(UTC)):  # after each backup, after a failure, or once set up
                offsite()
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
    if cmd == "offsite":
        if not offsite_enabled():
            print(f"Off-site copy is off: {RCLONE_CONFIG} not found (run scripts/offsite_setup.ps1).")
            return 2
        return 0 if offsite() else 1
    if cmd == "offsite-list":
        if not offsite_enabled():
            print(f"Off-site copy is off: {RCLONE_CONFIG} not found.")
            return 2
        print("\n".join(offsite_names()) or "no off-site dumps yet")
        return 0
    if cmd == "fetch":
        return fetch(sys.argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
