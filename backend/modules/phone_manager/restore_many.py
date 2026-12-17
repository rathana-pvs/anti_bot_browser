"""Restore several Phone Manager backups into Android users of one phone, one after another.

Each restore is the ordinary restore job (`jobs.start_restore`): it saves the user's data first,
holds the whole phone and puts it back afterwards, so restores never overlap. This runs them in
turn in the background, so it carries on when the screen is closed. A phone busy with other work
is waited for; anything else that stops a restore is noted and the next one is started.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from backend.core.jobs import maintenance_jobs
from backend.services import android_devices

POLL_SECONDS = 2.0
# How long to wait for the phone when other Phone Manager work holds it before giving up on a restore.
BUSY_WAIT_SECONDS = 15 * 60
MAX_ITEMS = 50

_lock = threading.Lock()
_runs: dict[str, dict[str, Any]] = {}


def status(serial: str) -> dict[str, Any] | None:
    with _lock:
        run = _runs.get(android_devices.canonical_serial(serial))
        return {**run, "failed": list(run["failed"])} if run else None


def start(serial: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Starts restoring each {backup_id, user_id, user_serial, replace_account, new_account} in turn; returns the
    run's status. Each user and each backup may be named once."""
    from backend.modules.phone_manager import jobs
    phone = android_devices.canonical_serial(serial)
    if not 0 < len(items) <= MAX_ITEMS:
        raise jobs.AdmissionRefused(f"Choose between 1 and {MAX_ITEMS} backups to restore.")
    if len({item["user_id"] for item in items}) != len(items):
        raise jobs.AdmissionRefused("Each backup needs its own Android user.")
    if len({item["backup_id"] for item in items}) != len(items):
        raise jobs.AdmissionRefused("A backup is listed twice.")
    if any(item["user_id"] == android_devices.CONTROL_USER_ID for item in items):
        raise jobs.AdmissionRefused("The phone's owner user can't be restored into.")
    _refuse_duplicates(jobs, phone, items)
    from backend.modules.phone_manager import read_all
    if read_all.running(phone) in (read_all.BACKUP, read_all.CLEAN):
        raise jobs.PhoneBusy("Every user on this phone is being backed up or cleaned. Try again when it finishes.")
    with _lock:
        if (_runs.get(phone) or {}).get("running"):
            raise jobs.PhoneBusy("Backups are already being restored on this phone.")
        # `queue`: each restore in the order it runs, so each user and backup can show it is waiting.
        _runs[phone] = {"phone": phone, "running": True, "total": len(items), "done": 0, "current_user": None,
                        "queue": [{"user_id": item["user_id"], "backup_id": item["backup_id"]} for item in items],
                        "failed": [], "started": time.time(), "finished": None}
    threading.Thread(target=_run, args=(phone, items), name=f"restore-many-{phone}", daemon=True).start()
    return status(phone) or {}


def _refuse_duplicates(jobs, phone: str, items: list[dict[str, Any]]) -> None:
    """A phone holds each Facebook identity once: two backups of one identity, or one already on a
    user this run doesn't overwrite, are refused before anything starts."""
    overwritten = frozenset(item["user_id"] for item in items)
    seen: dict[str, dict[str, Any]] = {}
    for item in items:
        try:
            backup = jobs.resolve_source("phone_manager", item["backup_id"])
        except jobs.AdmissionRefused:
            continue  # its own restore says what is wrong with it
        uid, name = backup.get("account_uid"), backup.get("account_name")
        if not uid:
            continue
        if uid in seen:
            raise jobs.AdmissionRefused(f"Two of these backups are the same Facebook account{f' ({name})' if name else ''}. "
                                        "A phone holds each account once: keep one of them.")
        seen[uid] = item
        holder = jobs.holder_on_phone(phone, uid, item["user_id"], skip=overwritten)
        if holder:
            raise jobs.AdmissionRefused(jobs.duplicate_refusal(holder, name))


def _update(phone: str, **changes: Any) -> None:
    with _lock:
        _runs[phone].update(changes)


def _run(phone: str, items: list[dict[str, Any]]) -> None:
    from backend.modules.phone_manager import jobs
    try:
        for item in items:
            _update(phone, current_user=item["user_id"])
            problem = _restore_one(jobs, phone, item)
            with _lock:
                run = _runs[phone]
                run["done"] += 1
                if problem:
                    run["failed"].append({"user_id": item["user_id"], "backup_id": item["backup_id"], "error": problem})
    except Exception as error:  # never leave the run marked running
        with _lock:
            _runs[phone]["failed"].append({"user_id": None, "backup_id": None, "error": f"Stopped: {error}"})
    finally:
        _update(phone, running=False, current_user=None, finished=time.time())


def _restore_one(jobs, phone: str, item: dict[str, Any]) -> str | None:
    """Restores one backup and waits for it to end. Returns why it did not succeed, or None."""
    deadline = time.time() + BUSY_WAIT_SECONDS
    while True:
        try:
            job = jobs.start_restore(phone, item["user_id"], "phone_manager", item["backup_id"],
                                     replace_account=bool(item.get("replace_account")),
                                     new_account=item.get("new_account"),
                                     expected_user_serial=item.get("user_serial"))
            break
        except jobs.PhoneBusy as error:
            if time.time() >= deadline:
                return str(error)
            time.sleep(POLL_SECONDS * 5)
        except jobs.AdmissionRefused as error:
            return str(error)
    while True:
        current = maintenance_jobs.get(job["id"])
        if current is None:
            return "The restore job is no longer known."
        if current["state"] != maintenance_jobs.RUNNING:
            return None if current["state"] == maintenance_jobs.SUCCEEDED else (current.get("error") or "The restore did not finish.")
        time.sleep(POLL_SECONDS)
