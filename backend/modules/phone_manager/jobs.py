"""Phone Manager maintenance jobs: admission, worker lifecycle and recovery.

Starting a capture, in order:
1. The phone must be known, connected over USB, and managed by this PC.
2. The phone is reserved for maintenance in one step (refused, naming the holder, if anything
   else has it), and the job is recorded.
3. A worker process starts in its own session, so closing the desktop window or restarting the
   backend does not stop it. Its process is recorded on the job and the reservation.

When the worker exits, its result.json decides the outcome:
- success: the archive is filed in Phone Manager's library and the phone is released;
- a reported failure: nothing is filed, the phone was put back by the worker, and it is released;
- no result (killed, crashed): the job is `interrupted` and the phone stays held until someone
  checks it and frees it on the Devices tab. Nothing is ever restarted automatically.

A restore is admitted the same way, and also refused while Hybrid's own server runs (two
controllers must never drive one phone). Its source archive is copied into the job's folder and
checked against its recorded checksum first; Hybrid's copy is only read. When its worker exits:
- the snapshot of the user's previous data, if one was taken, is filed as a "Before restore" backup
  whatever the outcome;
- success: the restore is recorded and, when the backup is not the linked account's own, that
  account is unlinked from the user and put on hold; the phone is released;
- a reported failure: released, unless putting the previous data back failed too: then, as with no
  result at all, the phone stays held for someone to check.

After a backend restart, `reconcile` applies the same rules, waiting first for any worker that is
still running.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from typing import Any

import psutil

from backend.config import AUTOMATION_PYTHON, AUTOMATION_RUNNER, ROOT_DIR
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import hybrid_library, identities, library
from backend.modules.phone_manager.operations import capture as capture_op
from backend.modules.phone_manager.operations import restore as restore_op
from backend.services import android_devices
from backend.services.adb_client import AdbClient, AdbError

MODULE = "phone_manager"
CAPTURE = "capture"
RESTORE = "restore"
READ = "read"
OPERATIONS = (CAPTURE, RESTORE, READ)
SOURCES = ("phone_manager", "hybrid")
WORKER = AUTOMATION_RUNNER.with_name("phone_manager_worker.py")

_finishing = threading.Lock()


class AdmissionRefused(RuntimeError):
    """The capture can't start; the message says why, for the person who asked."""


class PhoneBusy(AdmissionRefused):
    pass


class NotFound(AdmissionRefused):
    pass


def _holder(job_id: str, operation: str = CAPTURE) -> str:
    return f"maintenance:{operation}:{job_id}"


def _live_device(client: AdbClient, phone: str) -> dict | None:
    return next((device for device in client.devices()
                 if device["serial"] == phone or phone in device.get("aliases", [])), None)


def _busy_reason(current: dict) -> str:
    if current.get("holder") == "switching":
        return "This phone is switching users. Try again when it finishes."
    activity = android_devices.JOB_ACTIVITY.get(str(current.get("holder", "")).split(":", 1)[0], "busy")
    if current.get("state") == phone_reservations.INTERRUPTED:
        return "This phone's last maintenance was interrupted. Check the phone and free it on the Devices tab first."
    return f"This phone is {activity}. Try again when it finishes."


def _admit(serial: str, user_id: int, client: AdbClient, verb: str) -> tuple[str, dict, dict, dict | None]:
    """Checks shared by every operation; returns the phone, its record, the scanned user and the
    account linked to that user."""
    from backend.services import android_ownership
    phone = android_devices.canonical_serial(serial)
    record = android_devices.load_store()["devices"].get(phone)
    if record is None:
        raise AdmissionRefused("This phone is not known. Add it on the Devices page first.")
    if user_id < 1:
        raise AdmissionRefused(f"Choose a secondary Android user; the main user (0) is never {verb}.")
    pid = hybrid_library.hybrid_running()
    if pid:
        raise AdmissionRefused(f"Hybrid Phone Manager is running (process {pid}). Close it first, so only one app drives the phone.")
    try:
        live = _live_device(client, phone)
    except AdbError as exc:
        raise AdmissionRefused(f"The phone could not be reached: {exc}") from exc
    if live is None or live.get("state") != "device":
        raise AdmissionRefused("Connect the phone and allow USB debugging, then try again.")
    if live.get("connection") != "usb":
        raise AdmissionRefused("Connect the phone by USB. This restarts ADB, which drops a Wi-Fi connection.")
    try:
        android_ownership.ensure_primary(phone, client)
    except ValueError as exc:
        raise AdmissionRefused(str(exc)) from exc
    scanned = next((row for row in (record.get("last_scan") or {}).get("users") or [] if row.get("user_id") == user_id), {})
    account = linked_account(phone, user_id)
    return phone, record, scanned, account


def linked_account(phone: str, user_id: int) -> dict | None:
    return next((link for link in android_devices.linked_profiles()
                 if link["runtime"].get("device_serial") == phone and link["runtime"].get("android_user_id") == user_id), None)


def start_capture(serial: str, user_id: int, client: AdbClient | None = None) -> dict[str, Any]:
    """Admits and starts a backup capture of one Android user; returns the job."""
    client = client or AdbClient()
    phone, record, scanned, account = _admit(serial, user_id, client, "backed up")
    target = {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
              "user_name": scanned.get("name"), "profile_id": account and account["profile_id"],
              "profile_name": account and account["name"]}

    job_id = maintenance_jobs.new_id()
    return _launch(job_id, CAPTURE, target, f"Back up user {user_id} on {target['phone_label']}",
                   lambda staging: _spawn(CAPTURE, phone, user_id, staging))


def _launch(job_id: str, operation: str, target: dict, title: str, spawn, prepare=None) -> dict[str, Any]:
    """Reserves the phone, records the job and starts its worker. `prepare(staging)` runs after the
    phone is reserved and before the worker starts (a restore copies its source archive)."""
    phone = target["phone"]
    holder = _holder(job_id, operation)
    acquired, current = android_devices.hold_for_maintenance(phone, holder, attempt_id=job_id)
    if not acquired:
        raise PhoneBusy(_busy_reason(current))
    job = maintenance_jobs.create(MODULE, operation, target, title, job_id=job_id)
    staging = library.staging_dir(job_id)
    try:
        if prepare:
            prepare(staging)
        proc = spawn(staging)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, AdmissionRefused) else f"The worker could not start: {exc}"
        maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=reason)
        library.discard_staging(job_id)
        phone_reservations.release(phone, holder)
        raise (exc if isinstance(exc, AdmissionRefused) else AdmissionRefused(reason)) from exc
    try:
        started = psutil.Process(proc.pid).create_time()
    except psutil.Error:
        started = None
    android_devices.attach_job_process(phone, holder, proc.pid)
    maintenance_jobs.update(job_id, worker_pid=proc.pid, worker_started=started,
                            started_at=maintenance_jobs.now(), stage="started")
    threading.Thread(target=_watch_process, args=(job_id, proc), name=f"pm-{operation}-{job_id}", daemon=True).start()
    return maintenance_jobs.get(job_id) or job


def _spawn(operation: str, phone: str, user_id: int, staging, *extra: str) -> subprocess.Popen:
    from backend.services.automation_service import automation_worker_env
    return subprocess.Popen(
        [str(AUTOMATION_PYTHON), "-u", str(WORKER), operation, "--serial", phone, "--user", str(user_id),
         "--out", str(staging), *extra],
        cwd=str(ROOT_DIR), env=automation_worker_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, start_new_session=True)


def _watch_process(job_id: str, proc: subprocess.Popen) -> None:
    """Feeds the worker's progress to the job, then settles the job when it exits."""
    for line in proc.stdout or []:
        line = line.strip()
        try:
            event = json.loads(line) if line.startswith("{") else None
        except ValueError:
            event = None
        if isinstance(event, dict) and event.get("event") == "progress":
            maintenance_jobs.progress(job_id, str(event.get("stage")), event.get("message"))
    proc.wait()
    settle(job_id)


def _watch_pid(job_id: str, pid: int) -> None:
    """A worker from before a restart: no output to read, so wait for it to end."""
    try:
        psutil.Process(pid).wait()
    except psutil.Error:
        pass
    settle(job_id)


# --- reading a user's identity -----------------------------------------------------------------------

def start_read(serial: str, user_id: int, client: AdbClient | None = None) -> dict[str, Any]:
    """Admits and starts reading which Facebook identity a user holds; returns the job."""
    client = client or AdbClient()
    phone, record, scanned, account = _admit(serial, user_id, client, "read")
    target = {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
              "user_name": scanned.get("name"), "user_serial": scanned.get("user_serial"),
              "profile_id": account and account["profile_id"], "profile_name": account and account["name"]}
    extra = ("--user-serial", str(scanned["user_serial"])) if scanned.get("user_serial") is not None else ()
    job_id = maintenance_jobs.new_id()
    return _launch(job_id, READ, target, f"Read who is on user {user_id} on {target['phone_label']}",
                   lambda staging: _spawn(READ, phone, user_id, staging, *extra))


def _settle_read(job: dict[str, Any]) -> dict[str, Any] | None:
    job_id, target = job["id"], job["target"]
    phone, holder = target["phone"], _holder(job_id, READ)
    result = capture_op.read_result(library.LIBRARY_DIR / "staging" / job_id)
    library.discard_staging(job_id)
    if result is None:
        # ADB may still be root, or the user left started: keep the phone held for a look.
        phone_reservations.interrupt(phone, holder)
        return maintenance_jobs.finish(job_id, maintenance_jobs.INTERRUPTED,
                                       error="The read stopped without finishing. Check the phone, then free it on the Devices tab.")
    phone_reservations.release(phone, holder, include_interrupted=True)
    if result.get("status") != "succeeded":
        return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=result.get("error") or "The read failed.")
    found = result.get("identity") or {}
    if found.get("user_id") != target["user_id"]:
        return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error="The worker read a different user than requested.")
    identity = {"uid": found.get("uid"), "name": found.get("name")}
    account_change = _learned(phone, {**target, "user_serial": found.get("user_serial")}, identity, library.READ, job_id)
    return maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result={
        "identity": identity, "facebook_installed": found.get("facebook_installed", True),
        "account_change": account_change, "warnings": found.get("warnings") or []})


# --- restore ------------------------------------------------------------------------------------------

def resolve_source(source: str, backup_id: str) -> dict[str, Any]:
    """The backup a restore would use: where its archive is, its checksum, and whose it is."""
    if source == "phone_manager":
        backup = library.get(backup_id)
        if backup is None:
            raise NotFound("That backup is not in Phone Manager's library.")
        uid, name = backup.get("identity_uid"), None
        if uid is None:
            # A backup filed before identities were recorded: read it once from the archive.
            found = identities.identity_in_archive(library.archive_path(backup))
            uid, name = found["uid"], found["name"]
            if uid:
                library.set_backup_identity(backup_id, uid)
                library.upsert_identity(uid, name, "capture")
        known = next((row for row in library.identities() if row["uid"] == uid), None) if uid else None
        return {"source": source, "backup_id": backup_id, "path": library.archive_path(backup),
                "sha256": backup["sha256"], "size": backup["size"], "filename": backup["filename"],
                "profile_id": backup.get("profile_id"), "account_uid": uid,
                "account_name": (known and known["name"]) or name or backup.get("profile_name"), "kind": backup.get("kind")}
    if source == "hybrid":
        try:
            path, row = hybrid_library.backup_file(backup_id)
        except hybrid_library.LibraryUnavailable as exc:
            raise NotFound(str(exc)) from exc
        return {"source": source, "backup_id": backup_id, "path": path, "sha256": row["sha256"],
                "size": row["size"], "filename": row["filename"], "profile_id": None,
                "account_name": row.get("account_name"), "account_uid": row.get("account_uid"), "kind": "backup"}
    raise AdmissionRefused("Choose a backup from Phone Manager's library or Hybrid's library.")


def restore_effect(backup: dict[str, Any], account: dict | None) -> dict[str, Any]:
    """What a restore does to the account linked to the user. It is the same identity only when the
    backup's UID and the account's `facebook_uid` are both known and equal; anything else, an unknown
    UID on either side included, counts as a different identity."""
    account_uid = account and identities.account_uid(account["profile_id"])
    same = bool(account_uid and backup.get("account_uid") == account_uid)
    return {"account": account and {"profile_id": account["profile_id"], "name": account["name"], "facebook_uid": account_uid},
            "same_identity": same, "detaches_account": bool(account) and not same}


def restore_preview(serial: str, user_id: int, source: str, backup_id: str) -> dict[str, Any]:
    """For the confirmation: the backup, the user, and what happens to the linked account."""
    phone = android_devices.canonical_serial(serial)
    record = android_devices.load_store()["devices"].get(phone)
    if record is None:
        raise NotFound("This phone is not known.")
    backup = resolve_source(source, backup_id)
    scanned = next((row for row in (record.get("last_scan") or {}).get("users") or [] if row.get("user_id") == user_id), None)
    if scanned is None:
        raise AdmissionRefused(f"User {user_id} was not in the phone's last scan. Scan the phone first.")
    return {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
            "user_name": scanned.get("name"),
            "backup": {key: backup[key] for key in ("source", "backup_id", "filename", "size", "account_name",
                                                       "account_uid", "kind")},
            **restore_effect(backup, linked_account(phone, user_id))}


def start_restore(serial: str, user_id: int, source: str, backup_id: str, *, replace_account: bool = False,
                  client: AdbClient | None = None) -> dict[str, Any]:
    """Admits and starts restoring a backup into one Android user; returns the job. When the user is
    linked to an account and the backup is not that account's own, `replace_account` must be set:
    the person confirmed that the account will be unlinked and put on hold."""
    client = client or AdbClient()
    phone, record, scanned, account = _admit(serial, user_id, client, "restored")
    if not scanned:
        raise AdmissionRefused(f"User {user_id} was not in the phone's last scan. Scan the phone first.")
    backup = resolve_source(source, backup_id)
    if backup["size"] > capture_op.MAX_COMPRESSED:
        raise AdmissionRefused("That backup is larger than 128 MiB.")
    effect = restore_effect(backup, account)
    if effect["detaches_account"] and not replace_account:
        raise AdmissionRefused(f"User {user_id} holds the account \"{account['name']}\". Confirm that restoring "
                               "another identity unlinks that account and puts it on hold.")
    target = {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
              "user_name": scanned.get("name"), "user_serial": scanned.get("user_serial"),
              "profile_id": account and account["profile_id"], "profile_name": account and account["name"],
              "source": source, "backup_id": backup_id, "backup_filename": backup["filename"],
              "account_uid": backup["account_uid"], "account_name": backup["account_name"],
              "same_identity": effect["same_identity"],
              "detach_profile_id": account["profile_id"] if effect["detaches_account"] else None}

    def prepare(staging):
        copy = staging / restore_op.SOURCE_NAME
        try:
            shutil.copyfile(backup["path"], copy)
        except OSError as exc:
            raise AdmissionRefused(f"The backup file could not be read: {exc}") from exc
        copy.chmod(0o600)
        if library._sha256(copy) != backup["sha256"]:
            raise AdmissionRefused("The backup file no longer matches its recorded checksum; it was not restored.")

    extra = ("--user-serial", str(scanned["user_serial"])) if scanned.get("user_serial") is not None else ()
    job_id = maintenance_jobs.new_id()
    return _launch(job_id, RESTORE, target, f"Restore {backup['filename']} into user {user_id} on {target['phone_label']}",
                   lambda staging: _spawn(RESTORE, phone, user_id, staging, *extra), prepare)


# --- settling ---------------------------------------------------------------------------------------

def _learned(phone: str, target: dict, found: dict, how: str, job_id: str) -> dict | None:
    """What the phone was shown to hold on a user: recorded, filed as an identity, and applied to
    the account linked to that user (one identity per account; a changed identity holds it)."""
    library.observe(phone, target["user_id"], target.get("user_serial"), found.get("uid"), found.get("name"), how, job_id)
    if not found.get("uid"):
        return None
    library.upsert_identity(found["uid"], found.get("name"), how)
    return identities.apply_to_account(phone, target["user_id"], found["uid"])


def settle(job_id: str) -> dict[str, Any] | None:
    """Decides a finished worker's job from its result.json and frees the phone when that is safe."""
    with _finishing:
        job = maintenance_jobs.get(job_id)
        if job is None or job["state"] != maintenance_jobs.RUNNING:
            return job
        if job["operation"] == RESTORE:
            return _settle_restore(job)
        if job["operation"] == READ:
            return _settle_read(job)
        return _settle_capture(job)


def _settle_capture(job: dict[str, Any]) -> dict[str, Any] | None:
    job_id = job["id"]
    phone, holder = job["target"]["phone"], _holder(job_id)
    staging = library.LIBRARY_DIR / "staging" / job_id
    result = capture_op.read_result(staging)
    if result is None:
        # No outcome: the phone may be part-way (users stopped, ADB as root). Keep it held.
        phone_reservations.interrupt(phone, holder)
        library.discard_staging(job_id)
        return maintenance_jobs.finish(job_id, maintenance_jobs.INTERRUPTED,
                                       error="The backup stopped without finishing. Check the phone, then free it on the Devices tab.")
    if result.get("status") == "succeeded":
        reported = result.get("origin") or {}
        if reported.get("user_id") != job["target"]["user_id"]:
            library.discard_staging(job_id)
            phone_reservations.release(phone, holder, include_interrupted=True)
            return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED,
                                           error="The backup came from a different user than requested; it was not saved.")
        # What the job was started for is authoritative; the worker adds what it read on the phone.
        origin = {**reported, **job["target"]}
        archive = staging / capture_op.ARCHIVE_NAME
        found = identities.identity_in_archive(archive)
        try:
            backup = library.register(job_id, archive, origin, identity_uid=found["uid"])
        except Exception as exc:  # noqa: BLE001
            phone_reservations.release(phone, holder, include_interrupted=True)
            return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED,
                                           error=f"The backup was taken but could not be saved: {exc}")
        library.discard_staging(job_id)
        account_change = _learned(phone, origin, found, library.CAPTURED, job_id)
        phone_reservations.release(phone, holder, include_interrupted=True)
        return maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result={
            "backup_id": backup["id"], "filename": backup["filename"], "size": backup["size"],
            "identity": found, "account_change": account_change, "warnings": origin.get("warnings") or []})
    library.discard_staging(job_id)
    phone_reservations.release(phone, holder, include_interrupted=True)
    return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=result.get("error") or "The backup failed.")


def _settle_restore(job: dict[str, Any]) -> dict[str, Any] | None:
    job_id, target = job["id"], job["target"]
    phone, holder = target["phone"], _holder(job_id, RESTORE)
    staging = library.LIBRARY_DIR / "staging" / job_id
    result = restore_op.read_result(staging)
    state = restore_op.read_state(staging) or {}

    # The user's previous data is filed first, whatever happened: it may be the only copy left.
    snapshot_backup, snapshot_error = None, None
    snapshot = restore_op.read_snapshot(staging)
    if snapshot and snapshot.get("had_data"):
        before = identities.identity_in_archive(staging / restore_op.SNAPSHOT_NAME)
        try:
            if before["uid"]:
                library.upsert_identity(before["uid"], before["name"], "capture")
            snapshot_backup = library.register(
                job_id, staging / restore_op.SNAPSHOT_NAME,
                {**target, "user_serial": snapshot.get("user_serial", target.get("user_serial"))},
                kind=library.KIND_BEFORE_RESTORE, note=f"Before restoring {target.get('backup_filename')}",
                identity_uid=before["uid"])
        except Exception as exc:  # noqa: BLE001
            snapshot_error = f"The previous data could not be filed; it stays in {staging}: {exc}"
    snapshot_id = snapshot_backup and snapshot_backup["id"]
    written = identities.identity_in_archive(staging / restore_op.SOURCE_NAME)
    if not written["uid"] and target.get("account_uid"):
        written = {"uid": target["account_uid"], "name": target.get("account_name")}

    def finish(state_name: str, *, error: str | None = None, result_fields: dict | None = None,
               keep_held: bool = False) -> dict[str, Any] | None:
        if keep_held:
            phone_reservations.interrupt(phone, holder)
        else:
            phone_reservations.release(phone, holder, include_interrupted=True)
        if not snapshot_error:
            library.discard_staging(job_id)
        if snapshot_error:
            error = f"{error} {snapshot_error}" if error else snapshot_error
        return maintenance_jobs.finish(job_id, state_name, error=error,
                                       result={"snapshot_backup_id": snapshot_id, **(result_fields or {})})

    if result is None:
        changed = bool(state.get("data_changed"))
        detail = ("Facebook's data for this user may be part-written; keep Facebook closed for it and restore the "
                  "'Before restore' backup." if changed else "The user's data was not changed.")
        return finish(maintenance_jobs.INTERRUPTED, keep_held=True,
                      error=f"The restore stopped without finishing ({state.get('stage', 'not started')}). {detail} "
                            "Check the phone, then free it on the Devices tab.")
    if result.get("status") == "succeeded":
        restored = result.get("restored") or {}
        if restored.get("user_id") != target["user_id"]:
            return finish(maintenance_jobs.FAILED, keep_held=True,
                          error="The worker reported restoring a different user than requested. Check the phone.")
        detached = False
        if target.get("detach_profile_id"):
            detached = android_devices.detach_from_user(
                target["detach_profile_id"],
                f"User {target['user_id']} on {target['phone_label']} was restored from {target.get('backup_filename')}")
        account_change = _learned(phone, {**target, "user_serial": restored.get("user_serial")}, written,
                                  library.RESTORED, job_id)
        library.record_restore({
            "job_id": job_id, "phone": phone, "user_id": target["user_id"], "user_serial": restored.get("user_serial"),
            "source": target["source"], "backup_id": target["backup_id"], "backup_filename": target.get("backup_filename"),
            "account_uid": target.get("account_uid"), "account_name": target.get("account_name"),
            "snapshot_backup_id": snapshot_id, "detached_profile_id": target["detach_profile_id"] if detached else None,
            "finished": time.time()})
        return finish(maintenance_jobs.SUCCEEDED, result_fields={
            "files": restored.get("files"), "identity": written, "account_change": account_change,
            "detached_profile_id": target["detach_profile_id"] if detached else None,
            "detached_profile_name": target.get("profile_name") if detached else None,
            "warnings": restored.get("warnings") or []})
    return finish(maintenance_jobs.FAILED, keep_held=bool(result.get("rollback_failed")),
                  error=result.get("error") or "The restore failed.",
                  result_fields={"data_changed": bool(result.get("data_changed"))})


def reconcile() -> list[str]:
    """At startup: waits on workers that outlived the last run, settles the rest. Returns the
    job IDs still running."""
    waiting = []
    for job in maintenance_jobs.running():
        if job["operation"] not in OPERATIONS or job["module"] != MODULE:
            continue
        if job.get("worker_pid") and phone_reservations.process_alive(job["worker_pid"], job.get("worker_started")):
            waiting.append(job["id"])
            threading.Thread(target=_watch_pid, args=(job["id"], job["worker_pid"]),
                             name=f"pm-{job['operation']}-{job['id']}", daemon=True).start()
        else:
            settle(job["id"])
    return waiting
