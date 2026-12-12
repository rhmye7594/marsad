"""In-process scheduler.

Runs the monitoring cycle on a timer inside the web process, so the whole
platform fits on one small machine with no Celery, Redis or extra worker.
Two protections keep a restart from ingesting twice:

* a PostgreSQL advisory lock, so two processes (or two threads) never run a
  cycle at the same time;
* URL fingerprints on every article, so re-reading a feed cannot store the
  same item twice.

The layers stay separate (``ingest``, ``classifier``, ``search``,
``notifications``), so replacing this scheduler with a real queue later does not
touch the rest of the code.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
import threading
import time
from typing import Optional

from sqlalchemy import select, text

from .config import settings
from .db import session_scope
from .models import SystemState

log = logging.getLogger("marsad.scheduler")

LOCK_KEY = 872341  # arbitrary constant used with pg_try_advisory_lock


class MonitorScheduler:
    def __init__(self, interval_seconds: Optional[int] = None):
        self.interval = interval_seconds or settings.ingest_interval_seconds
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._last_backup_date: Optional[dt.date] = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="marsad-scheduler", daemon=True)
        self._thread.start()
        log.info("scheduler started (interval=%ss)", self.interval)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    # -- loop --------------------------------------------------------------
    def _loop(self) -> None:
        if settings.ingest_on_startup:
            self._maybe_run("startup")
        while not self._stop.wait(self.interval):
            self._maybe_run("scheduler")
            self._maybe_backup()

    def _maybe_run(self, trigger: str) -> None:
        try:
            with session_scope() as session:
                enabled = session.get(SystemState, "monitor_enabled")
                if enabled is not None and enabled.value == "false":
                    log.info("monitoring paused by an administrator")
                    return
            self.run_once(trigger)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("scheduled cycle failed: %s", exc)

    def run_once(self, trigger: str = "manual") -> dict:
        from .ingest.runner import run_cycle

        with session_scope() as session:
            acquired = session.scalar(text("SELECT pg_try_advisory_lock(:key)").bindparams(key=LOCK_KEY))
            if not acquired:
                log.info("another monitoring cycle is running; skipping")
                return {"skipped": True, "reason": "cycle_already_running"}
            try:
                stats = run_cycle(session, trigger=trigger)
                return stats.as_dict()
            finally:
                session.execute(text("SELECT pg_advisory_unlock(:key)").bindparams(key=LOCK_KEY))

    # -- backups -----------------------------------------------------------
    def _maybe_backup(self) -> None:
        today = dt.date.today()
        if self._last_backup_date == today or dt.datetime.now().hour < settings.backup_hour:
            return
        self._last_backup_date = today
        try:
            from .cli import backup_database

            path = backup_database()
            log.info("daily backup written to %s", path)
        except Exception as exc:  # pragma: no cover
            log.error("backup failed: %s", exc)


scheduler = MonitorScheduler()
