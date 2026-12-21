"""Durable phone reservations: at most one holder per physical phone.

Every queued phone job, and later every Phone Manager operation, reserves the phone here before
touching it. The record lives in memory, which is authoritative for this backend (only one backend
runs at a time), and is written to disk on every change so it survives a crash or restart.

A reservation left by an earlier run of the backend is settled before it is trusted or dropped:

- While the process it recorded is still alive (a phone runner outliving the backend), the
  reservation stays, so nothing else starts on that phone while it may still be changing it.
- Once that process is gone, an `auto` reservation (queued automation, whose own queue recovery
  decides what happened) is released, and a `review` reservation (maintenance such as a restore or
  a flash) becomes `interrupted` and keeps the phone until someone clears it after checking it.

Phones are matched through an identity resolver (the device store's canonical serial), so a
reservation taken under a Wi-Fi alias still holds the phone when it is later asked for over USB.
"""
from __future__ import annotations

import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable

import psutil

from backend.config import DATA_DIR
from backend.db.runtime import database_for
from backend.stores import sql_phone_work
from backend.services.profile_service import atomic_write_json

RESERVATIONS_FILE = DATA_DIR / "phone_reservations.json"
# Identifies this run of the backend; a record carrying another value was left by an earlier run.
RUN_ID = secrets.token_hex(8)

AUTO = "auto"
REVIEW = "review"
ACTIVE = "active"
INTERRUPTED = "interrupted"

_lock = threading.RLock()
_records: dict[str, dict[str, Any]] | None = None
_sql = threading.local()


@contextmanager
def _locked():
    database = database_for("accounts", RESERVATIONS_FILE)
    if database is None:
        with _lock:
            yield
        return
    with database.transaction(), _lock:
        _sql.records = sql_phone_work.reservations(database)
        try:
            yield
        finally:
            del _sql.records

_resolve: Callable[[str], str] = lambda serial: serial


class ReservationError(RuntimeError):
    pass


def use_identity(resolver: Callable[[str], str]) -> None:
    """Sets how a serial or alias maps to the phone's canonical identity."""
    global _resolve
    _resolve = resolver


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> dict[str, dict[str, Any]]:
    global _records
    if hasattr(_sql, "records"):
        return _sql.records
    if _records is None:
        import json
        try:
            data = json.loads(RESERVATIONS_FILE.read_text(encoding="utf-8"))
            items = data.get("reservations") if isinstance(data, dict) else None
            _records = {item["phone"]: item for item in items or []
                        if isinstance(item, dict) and isinstance(item.get("phone"), str)}
        except (OSError, ValueError):
            _records = {}
    return _records


def _save() -> None:
    if database := database_for("accounts", RESERVATIONS_FILE):
        sql_phone_work.save_reservations(database, _load())
        return
    atomic_write_json(RESERVATIONS_FILE, {"version": 1, "reservations": list(_load().values())})


def _process_alive(record: dict[str, Any]) -> bool:
    pid = record.get("pid")
    if not isinstance(pid, int):
        return False
    try:
        process = psutil.Process(pid)
        started = process.create_time()
        if process.status() == psutil.STATUS_ZOMBIE:
            return False  # exited; only its exit status is left to collect
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True  # It exists but can't be inspected; assume it is ours rather than release early.
    # A reused PID belongs to a process that started later than the one recorded.
    expected = record.get("pid_started")
    return expected is None or abs(started - expected) < 1.0


def _settle(key: str) -> dict[str, Any] | None:
    """Brings a record left by an earlier run up to date; None when it no longer holds the phone."""
    records = _load()
    record = records.get(key)
    if record is None or record.get("run_id") == RUN_ID or record.get("state") == INTERRUPTED:
        return record
    if _process_alive(record):
        return record
    if record.get("recovery") == REVIEW:
        record.update(state=INTERRUPTED, interrupted_at=_now())
        _save()
        return record
    del records[key]
    _save()
    return None


def _find(serial: str) -> tuple[str | None, dict[str, Any] | None]:
    target = _resolve(serial)
    for key in list(_load()):
        if key == serial or key == target or _resolve(key) == target:
            record = _settle(key)
            if record is not None:
                return key, record
    return None, None


def acquire(serial: str, holder: str, *, profile_id: str | None = None, recovery: str = AUTO,
            attempt_id: str | None = None) -> tuple[bool, dict[str, Any]]:
    """Reserves the phone for `holder` in one step. Returns (True, the new reservation) or
    (False, the reservation that holds it now), so a caller can say who has the phone."""
    if recovery not in (AUTO, REVIEW):
        raise ValueError(f"Unknown recovery mode: {recovery}")
    with _locked():
        _, current = _find(serial)
        if current is not None:
            return False, dict(current)
        record = {"phone": _resolve(serial), "holder": holder, "profile_id": profile_id,
                  "attempt_id": attempt_id, "recovery": recovery, "state": ACTIVE,
                  "run_id": RUN_ID, "acquired_at": _now(), "pid": None, "pid_started": None}
        _load()[record["phone"]] = record
        _save()
        return True, dict(record)


def release(serial: str, holder: str | None = None, *, include_interrupted: bool = False) -> bool:
    """Releases the phone. With `holder`, only that holder's reservation is released, so a late
    cleanup never frees a phone someone else has since reserved. An interrupted reservation is
    released only through `clear_interrupted`, or by its own holder with `include_interrupted`
    once that holder has established the work ended cleanly."""
    with _locked():
        key, record = _find(serial)
        if record is None or (holder is not None and record["holder"] != holder):
            return False
        if record.get("state") == INTERRUPTED and not (include_interrupted and holder is not None):
            return False
        del _load()[key]
        _save()
        return True


def attach_process(serial: str, holder: str, pid: int) -> None:
    """Records the process doing the work, so a restart can tell whether it is still running."""
    with _locked():
        _, record = _find(serial)
        if record is None or record["holder"] != holder:
            return
        try:
            started = psutil.Process(pid).create_time()
        except psutil.Error:
            started = None
        record.update(pid=pid, pid_started=started)
        _save()


def interrupt(serial: str, holder: str) -> bool:
    """Marks the holder's reservation interrupted: the work stopped without a clean outcome, so the
    phone stays held until someone checks it and clears it."""
    with _locked():
        _, record = _find(serial)
        if record is None or record["holder"] != holder:
            return False
        record.update(state=INTERRUPTED, interrupted_at=_now())
        _save()
        return True


def process_alive(pid: Any, started: Any) -> bool:
    """True while `pid` is the process recorded with that start time (not a reused PID)."""
    return _process_alive({"pid": pid, "pid_started": started})


def holder(serial: str) -> dict[str, Any] | None:
    """The reservation holding the phone, or None."""
    with _locked():
        _, record = _find(serial)
        return dict(record) if record else None


def reservations() -> list[dict[str, Any]]:
    with _locked():
        return [dict(record) for key in list(_load()) if (record := _settle(key)) is not None]


def reconcile() -> list[dict[str, Any]]:
    """Settles every reservation left by an earlier run; call at startup before admitting work."""
    return reservations()


def clear_interrupted(serial: str) -> dict[str, Any]:
    """Frees a phone whose maintenance was interrupted, once someone has checked it."""
    with _locked():
        key, record = _find(serial)
        if record is None or record.get("state") != INTERRUPTED:
            raise ReservationError("This phone has no interrupted reservation to clear.")
        if _process_alive(record):
            raise ReservationError("The maintenance worker is still running. Wait for it to finish.")
        del _load()[key]
        _save()
        return dict(record)


def reset_for_tests(path) -> None:
    """Points the store at `path` and forgets what is in memory."""
    global RESERVATIONS_FILE, _records
    RESERVATIONS_FILE = path
    _records = None
