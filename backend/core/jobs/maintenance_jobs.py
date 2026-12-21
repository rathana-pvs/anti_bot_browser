"""Durable maintenance jobs: backups, restores and repairs started from a module.

A job is recorded before any work starts and updated as it runs, so a crash or restart never
loses what was accepted. Like phone reservations, the record lives in memory (authoritative for
the one running backend) and is written to disk on every change.

States:
- `running`: accepted and being worked on (its worker may outlive a backend restart).
- `succeeded` / `failed`: finished; `failed` carries the reason.
- `interrupted`: the worker stopped without reporting an outcome (a crash, a restart). An
  interrupted job is never restarted automatically; someone checks the phone first.

Records keep no credentials or session contents, and their messages are bounded.
"""
from __future__ import annotations

import json
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from backend.config import DATA_DIR
from backend.db.runtime import database_for
from backend.stores import sql_phone_work
from backend.services.profile_service import atomic_write_json

JOBS_FILE = DATA_DIR / "maintenance_jobs.json"
KEEP_FINISHED = 200
MAX_MESSAGES = 50
MAX_TEXT = 500

RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
INTERRUPTED = "interrupted"
FINISHED = (SUCCEEDED, FAILED, INTERRUPTED)

_lock = threading.RLock()
_jobs: dict[str, dict[str, Any]] | None = None
_sql = threading.local()


@contextmanager
def _locked():
    database = database_for("accounts", JOBS_FILE)
    if database is None:
        with _lock:
            yield
        return
    with database.transaction(), _lock:
        _sql.records = sql_phone_work.jobs(database)
        try:
            yield
        finally:
            del _sql.records



def now() -> str:
    return datetime.now(timezone.utc).isoformat()


_now = now


def _short(text: Any) -> str | None:
    if text is None:
        return None
    text = str(text)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def _load() -> dict[str, dict[str, Any]]:
    global _jobs
    if hasattr(_sql, "records"):
        return _sql.records
    if _jobs is None:
        try:
            data = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
            _jobs = {job["id"]: job for job in data.get("jobs", []) if isinstance(job, dict) and job.get("id")}
        except (OSError, ValueError, AttributeError):
            _jobs = {}
    return _jobs


def _save() -> None:
    jobs = _load()
    finished = sorted((job for job in jobs.values() if job["state"] in FINISHED),
                      key=lambda job: job.get("ended_at") or "", reverse=True)
    for job in finished[KEEP_FINISHED:]:
        del jobs[job["id"]]
    if database := database_for("accounts", JOBS_FILE):
        sql_phone_work.save_jobs(database, jobs)
        return
    atomic_write_json(JOBS_FILE, {"version": 1, "jobs": list(jobs.values())})


def new_id() -> str:
    return secrets.token_hex(8)


def create(module: str, operation: str, target: dict[str, Any], title: str, job_id: str | None = None) -> dict[str, Any]:
    """Records an accepted job before any work starts."""
    with _locked():
        job = {"id": job_id or new_id(), "attempt_id": secrets.token_hex(8), "module": module,
               "operation": operation, "target": target, "title": _short(title), "state": RUNNING,
               "stage": "accepted", "messages": [], "created_at": _now(), "started_at": None,
               "ended_at": None, "error": None, "result": None, "worker_pid": None, "worker_started": None}
        _load()[job["id"]] = job
        _save()
        return dict(job)


def update(job_id: str, **fields: Any) -> dict[str, Any] | None:
    with _locked():
        job = _load().get(job_id)
        if job is None:
            return None
        if "error" in fields:
            fields["error"] = _short(fields["error"])
        job.update(fields)
        _save()
        return dict(job)


def progress(job_id: str, stage: str, message: str | None = None) -> None:
    with _locked():
        job = _load().get(job_id)
        if job is None or job["state"] != RUNNING:
            return
        job["stage"] = stage
        if message:
            job["messages"] = [*job["messages"], {"at": _now(), "text": _short(message)}][-MAX_MESSAGES:]
        _save()


def finish(job_id: str, state: str, *, error: str | None = None, result: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if state not in FINISHED:
        raise ValueError(f"Not a finished state: {state}")
    return update(job_id, state=state, stage=state, error=error, result=result, ended_at=_now())


def get(job_id: str) -> dict[str, Any] | None:
    with _locked():
        job = _load().get(job_id)
        return dict(job) if job else None


def jobs(limit: int = 50, *, module: str | None = None, operation: str | None = None) -> list[dict[str, Any]]:
    """Newest first: running jobs, then the most recently finished."""
    with _locked():
        values = [job for job in _load().values()
                  if (module is None or job["module"] == module) and (operation is None or job["operation"] == operation)]
        active = sorted((job for job in values if job["state"] == RUNNING), key=lambda job: job["created_at"], reverse=True)
        finished = sorted((job for job in values if job["state"] != RUNNING),
                          key=lambda job: job.get("ended_at") or job["created_at"], reverse=True)
        return [dict(job) for job in (active + finished)[:limit]]


def running() -> list[dict[str, Any]]:
    with _locked():
        return [dict(job) for job in _load().values() if job["state"] == RUNNING]


def reset_for_tests(path) -> None:
    global JOBS_FILE, _jobs
    JOBS_FILE = path
    _jobs = None
