"""Read, back up or clean every Android user on a phone, one after another.

One run per phone at a time, whatever it does, carrying on in the background when the screen is
closed. A phone busy with other work (or with ADB still root after a backup, for a clean) is waited
for; anything else that stops one user is noted and the next user is done.

- Read all: the ordinary read job (`jobs.start_read`) for each verified user but the owner. It holds
  the phone, restarts ADB as root for a few seconds and puts it back, so reads never overlap.
- Back up all: the ordinary backup job (`jobs.start_capture`) for each user `phone_users.plan` says
  to back up.
- Clean: `android_clean.clean_user` for each user the person confirmed that the plan still says
  may be cleaned. An account on this PC that lives on a cleaned user is deleted and its proxy freed.
  The plan is checked again just before each user, so a user that changed since
  the confirmation (a new login, a backup deleted) is skipped rather than wiped.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from backend.core.jobs import maintenance_jobs
from backend.services import android_devices

READ = "read"
BACKUP = "backup"
CLEAN = "clean"
POLL_SECONDS = 2.0
# How long to wait for the phone when other work holds it before giving up on a user.
BUSY_WAIT_SECONDS = 15 * 60
_DOING = {READ: "read", BACKUP: "backed up", CLEAN: "cleaned"}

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
        return {**run, "failed": list(run["failed"]), "skipped": list(run["skipped"]),
                "queue": list(run["queue"])} if run else None


def running(serial: str) -> str | None:
    """The operation running on this phone, or None."""
    with _lock:
        run = _runs.get(android_devices.canonical_serial(serial)) or {}
        return run.get("operation") if run.get("running") else None


def _begin(jobs, phone: str, operation: str, users: list[dict[str, Any]], skipped: list[dict[str, Any]],
           work: Callable[[dict[str, Any]], str | None]) -> dict[str, Any]:
    from backend.modules.phone_manager import restore_many
    if (restore_many.status(phone) or {}).get("running"):
        raise jobs.PhoneBusy("Backups are being restored on this phone. Try again when they finish.")
    with _lock:
        current = _runs.get(phone) or {}
        if current.get("running"):
            raise jobs.PhoneBusy(f"Every user on this phone is already being {_DOING[current['operation']]}.")
        # `queue`: the users in the order they are done, so each can show it is waiting.
        _runs[phone] = {"phone": phone, "operation": operation, "running": True, "total": len(users), "done": 0,
                        "current_user": None, "queue": [user["user_id"] for user in users],
                        "failed": [], "skipped": skipped, "started": time.time(), "finished": None}
    threading.Thread(target=_run, args=(phone, users, work), name=f"{operation}-all-{phone}", daemon=True).start()
    return status(phone) or {}


def start(serial: str) -> dict[str, Any]:
    """Starts reading every user on the phone in turn; returns the run's status."""
    from backend.modules.phone_manager import jobs
    phone = android_devices.canonical_serial(serial)
    users = users_to_read(phone)
    if not users:
        raise jobs.AdmissionRefused("No Android user to read: scan the phone on the Devices page first.")
    return _begin(jobs, phone, READ, users, [], lambda user: _read_one(jobs, phone, user["user_id"]))


def _skips(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"user_id": row["user_id"], "name": row["name"], "reason": row["reason"]}
            for row in rows if row["action"] == "skip"]


def start_backup(serial: str, only_missing: bool = True, user_ids: list[int] | None = None) -> dict[str, Any]:
    """Starts backing up, in turn, the users the plan says to; returns the run's status. With
    `user_ids`, only those users, and each is backed up even when it already has a backup."""
    from backend.modules.phone_manager import jobs, phone_users
    phone = android_devices.canonical_serial(serial)
    chosen = None if user_ids is None else {int(user_id) for user_id in user_ids}
    rows = phone_users.plan(phone, phone_users.BACKUP, only_missing=only_missing and chosen is None)["users"]
    if chosen is not None:
        if not chosen:
            raise jobs.AdmissionRefused("Choose the users to back up.")
        rows = [row for row in rows if row["user_id"] in chosen]
    users = [row for row in rows if row["action"] == phone_users.BACKUP]
    if not users:
        if chosen is not None and rows:
            raise jobs.AdmissionRefused("None of these users can be backed up now: "
                                        + "; ".join(f"user {row['user_id']}: {row['reason']}" for row in rows))
        raise jobs.AdmissionRefused("No Android user needs a backup." if rows else
                                    "No Android user to back up: scan the phone on the Devices page first.")
    return _begin(jobs, phone, BACKUP, users, _skips(rows),
                  lambda user: _job_one(jobs, lambda: jobs.start_capture(phone, user["user_id"]), "backup"))


def start_clean(serial: str, user_ids: list[int]) -> dict[str, Any]:
    """Starts cleaning, in turn, the confirmed users the plan says may be cleaned. Confirmed users
    the plan no longer allows are skipped with its reason; returns the run's status."""
    from backend.modules.phone_manager import jobs, phone_users
    phone = android_devices.canonical_serial(serial)
    confirmed = {int(user_id) for user_id in user_ids}
    if not confirmed:
        raise jobs.AdmissionRefused("Choose the users to clean.")
    if android_devices.CONTROL_USER_ID in confirmed:
        raise jobs.AdmissionRefused("The phone owner (user 0) is never cleaned.")
    rows = [row for row in phone_users.plan(phone, phone_users.CLEAN)["users"] if row["user_id"] in confirmed]
    unknown = confirmed - {row["user_id"] for row in rows}
    users = [row for row in rows if row["action"] == phone_users.CLEAN]
    skipped = _skips(rows) + [{"user_id": user_id, "name": None, "reason": "Not on the phone: scan it again"}
                              for user_id in sorted(unknown)]
    if not users:
        raise jobs.AdmissionRefused("None of these users can be cleaned now: "
                                    + "; ".join(f"user {row['user_id']}: {row['reason']}" for row in skipped))
    return _begin(jobs, phone, CLEAN, users, skipped, lambda user: _clean_one(phone, user))


def _update(phone: str, **changes: Any) -> None:
    with _lock:
        _runs[phone].update(changes)


def _run(phone: str, users: list[dict[str, Any]], work: Callable[[dict[str, Any]], str | None]) -> None:
    try:
        for user in users:
            _update(phone, current_user=user["user_id"])
            problem = work(user)
            with _lock:
                run = _runs[phone]
                run["done"] += 1
                if isinstance(problem, Skipped):
                    run["skipped"].append({"user_id": user["user_id"], "name": user.get("name"), "reason": str(problem)})
                elif problem:
                    run["failed"].append({"user_id": user["user_id"], "name": user.get("name"), "error": problem})
    except Exception as error:  # never leave the run marked running
        with _lock:
            _runs[phone]["failed"].append({"user_id": None, "name": None, "error": f"Stopped: {error}"})
    finally:
        _update(phone, running=False, current_user=None, finished=time.time())


class Skipped(str):
    """A user the run left alone on purpose (the plan changed), not a failure."""


def _read_one(jobs, phone: str, user_id: int) -> str | None:
    """Reads one user and waits for the read to end. Returns why it did not succeed, or None."""
    return _job_one(jobs, lambda: jobs.start_read(phone, user_id), "read")


def _job_one(jobs, begin: Callable[[], dict[str, Any]], noun: str) -> str | None:
    """Starts one maintenance job (waiting while the phone is busy) and waits for it to end.
    Returns why it did not succeed, or None."""
    deadline = time.time() + BUSY_WAIT_SECONDS
    while True:
        try:
            job = begin()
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
            return f"The {noun} job is no longer known."
        if current["state"] != maintenance_jobs.RUNNING:
            return None if current["state"] == maintenance_jobs.SUCCEEDED else (current.get("error") or f"The {noun} did not finish.")
        time.sleep(POLL_SECONDS)


def _clean_one(phone: str, user: dict[str, Any]) -> str | None:
    """Cleans one user once the plan still allows it, waiting while the phone is busy or ADB is
    root. Returns why it was not cleaned (a Skipped when the plan changed), or None."""
    from backend.modules.phone_manager import phone_users
    from backend.services import android_clean
    from backend.services.adb_client import AdbError
    deadline = time.time() + BUSY_WAIT_SECONDS
    while True:
        now = next((row for row in phone_users.plan(phone, phone_users.CLEAN)["users"]
                    if row["user_id"] == user["user_id"]), None)
        if now is None or now["user_serial"] != user["user_serial"]:
            return Skipped("The Android user changed since you confirmed: scan the phone and try again")
        if now["action"] != phone_users.CLEAN:
            return Skipped(now["reason"])
        try:
            android_clean.clean_user(phone, user["user_id"], user["user_serial"])
            return None
        except (android_devices.PhoneBusy, android_devices.PhoneSwitching) as error:
            if time.time() >= deadline:
                return str(error)
            time.sleep(POLL_SECONDS * 5)
        except (android_clean.StepFailed, ValueError, AdbError, android_devices.DeviceNotFound) as error:
            return str(error)
