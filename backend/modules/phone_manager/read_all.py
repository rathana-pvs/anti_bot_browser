"""Read every Android user on a phone, one after another.

Each read is the ordinary read job (`jobs.start_read`): it holds the phone, restarts ADB as root for
a few seconds and puts it back, so reads never overlap. This runs them in turn in the background,
so it carries on when the screen is closed. A phone busy with other work is waited for; anything
else that stops a read is noted and the next user is read.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from backend.core.jobs import maintenance_jobs
from backend.services import android_devices

POLL_SECONDS = 2.0
# How long to wait for the phone when other Phone Manager work holds it before giving up on a user.
BUSY_WAIT_SECONDS = 15 * 60

_lock = threading.Lock()
_runs: dict[str, dict[str, Any]] = {}


def users_to_read(phone: str) -> list[dict[str, Any]]:
    """The users a read can be started for: in the last scan, verified, and not the phone owner."""
    record = android_devices.load_store().get("devices", {}).get(phone) or {}
    return [{"user_id": user["user_id"], "name": user.get("name")}
            for user in ((record.get("last_scan") or {}).get("users") or [])
            if user.get("user_id") not in (None, android_devices.CONTROL_USER_ID) and user.get("user_serial") is not None]


def status(serial: str) -> dict[str, Any] | None:
    with _lock:
        run = _runs.get(android_devices.canonical_serial(serial))
        return {**run, "failed": list(run["failed"])} if run else None


def start(serial: str) -> dict[str, Any]:
    """Starts reading every user on the phone in turn; returns the run's status."""
    from backend.modules.phone_manager import jobs
    phone = android_devices.canonical_serial(serial)
    users = users_to_read(phone)
    if not users:
        raise jobs.AdmissionRefused("No Android user to read: scan the phone on the Devices page first.")
    with _lock:
        if (_runs.get(phone) or {}).get("running"):
            raise jobs.PhoneBusy("Every user on this phone is already being read.")
        _runs[phone] = {"phone": phone, "running": True, "total": len(users), "done": 0, "current_user": None,
                        "failed": [], "started": time.time(), "finished": None}
    threading.Thread(target=_run, args=(phone, users), name=f"read-all-{phone}", daemon=True).start()
    return status(phone) or {}


def _update(phone: str, **changes: Any) -> None:
    with _lock:
        _runs[phone].update(changes)


def _run(phone: str, users: list[dict[str, Any]]) -> None:
    from backend.modules.phone_manager import jobs
    try:
        for user in users:
            _update(phone, current_user=user["user_id"])
            problem = _read_one(jobs, phone, user["user_id"])
            with _lock:
                run = _runs[phone]
                run["done"] += 1
                if problem:
                    run["failed"].append({"user_id": user["user_id"], "name": user["name"], "error": problem})
    except Exception as error:  # never leave the run marked running
        with _lock:
            _runs[phone]["failed"].append({"user_id": None, "name": None, "error": f"Stopped: {error}"})
    finally:
        _update(phone, running=False, current_user=None, finished=time.time())


def _read_one(jobs, phone: str, user_id: int) -> str | None:
    """Reads one user and waits for the read to end. Returns why it did not succeed, or None."""
    deadline = time.time() + BUSY_WAIT_SECONDS
    while True:
        try:
            job = jobs.start_read(phone, user_id)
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
            return "The read job is no longer known."
        if current["state"] != maintenance_jobs.RUNNING:
            return None if current["state"] == maintenance_jobs.SUCCEEDED else (current.get("error") or "The read did not finish.")
        time.sleep(POLL_SECONDS)
