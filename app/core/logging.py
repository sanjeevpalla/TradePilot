"""Structured JSON logs (HLD §10 observability). Extra fields passed via ``extra=`` are included.

A log record with ``extra={"alert": True}`` at WARNING or above is also queued for Telegram (HLD §11): the
``AlertForwarder`` pushes it to the Redis list ``LOG_ALERTS_KEY`` from a background thread (logging never
waits on Redis), and the delivery worker sends it, the same message at most once per
``guard.log_alert_repeat_min``. ``"notify": False`` keeps a record off Telegram when a dedicated alert
already covers it (the feed down, a stale source, the token check...).
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import sys
import threading
from datetime import UTC, datetime

LOG_ALERTS_KEY = "tg:log_alerts"
LOG_ALERTS_MAX = 200

_STD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        out.update({k: v for k, v in vars(record).items() if k not in _STD})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


def alert_payload(record: logging.LogRecord) -> dict | None:
    """What goes to Telegram for a record, or None when it is not an alert to send."""
    if record.levelno < logging.WARNING or not getattr(record, "alert", False):
        return None
    if getattr(record, "notify", True) is False:
        return None
    error = getattr(record, "error", None)
    if error is None and record.exc_info and record.exc_info[1] is not None:
        e = record.exc_info[1]
        error = f"{type(e).__name__}: {e}"
    return {
        "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds"),
        "level": record.levelname,
        "logger": record.name,
        "msg": record.getMessage()[:300],
        "error": str(error)[:300] if error else None,
    }


class AlertForwarder(logging.Handler):
    """Queues alert-flagged records for Telegram; a daemon thread pushes them to Redis."""

    def __init__(self, redis_url: str):
        super().__init__(logging.WARNING)
        self._url = redis_url
        self._q: queue.SimpleQueue[str] = queue.SimpleQueue()
        threading.Thread(target=self._run, name="alert-forwarder", daemon=True).start()

    def emit(self, record: logging.LogRecord) -> None:
        with contextlib.suppress(Exception):
            payload = alert_payload(record)
            if payload is not None:
                self._q.put(json.dumps(payload, default=str))

    def _run(self) -> None:
        import redis  # sync client, only in this thread

        client = redis.Redis.from_url(self._url, socket_timeout=2, socket_connect_timeout=2)
        while True:
            item = self._q.get()
            with contextlib.suppress(Exception):  # Redis down: the alert is lost, the log line is not
                pipe = client.pipeline()
                pipe.rpush(LOG_ALERTS_KEY, item)
                pipe.ltrim(LOG_ALERTS_KEY, -LOG_ALERTS_MAX, -1)
                pipe.execute()


def setup_logging(level: str = "INFO", redis_url: str | None = None) -> None:
    """``redis_url`` forwards alert-flagged records to Telegram (long-running services only)."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    if redis_url:
        root.addHandler(AlertForwarder(redis_url))
    root.setLevel(level)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
