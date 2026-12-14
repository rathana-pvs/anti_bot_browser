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

After a backend restart, `reconcile` applies the same rules, waiting first for any worker that is
still running.
"""
from __future__ import annotations

import json
import subprocess
import threading
from typing import Any

import psutil

from backend.config import AUTOMATION_PYTHON, AUTOMATION_RUNNER, ROOT_DIR
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import library
from backend.modules.phone_manager.operations import capture as capture_op
from backend.services import android_devices
from backend.services.adb_client import AdbClient, AdbError

MODULE = "phone_manager"
CAPTURE = "capture"
WORKER = AUTOMATION_RUNNER.with_name("phone_manager_worker.py")

_finishing = threading.Lock()


class AdmissionRefused(RuntimeError):
    """The capture can't start; the message says why, for the person who asked."""


class PhoneBusy(AdmissionRefused):
    pass


def _holder(job_id: str) -> str:
    return f"maintenance:{CAPTURE}:{job_id}"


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


def start_capture(serial: str, user_id: int, client: AdbClient | None = None) -> dict[str, Any]:
    """Admits and starts a backup capture of one Android user; returns the job."""
    from backend.services import android_ownership
    client = client or AdbClient()
    phone = android_devices.canonical_serial(serial)
    record = android_devices.load_store()["devices"].get(phone)
    if record is None:
        raise AdmissionRefused("This phone is not known. Add it on the Devices page first.")
    if user_id < 1:
        raise AdmissionRefused("Choose a secondary Android user; the main user (0) is not backed up.")
    try:
        live = _live_device(client, phone)
    except AdbError as exc:
        raise AdmissionRefused(f"The phone could not be reached: {exc}") from exc
    if live is None or live.get("state") != "device":
        raise AdmissionRefused("Connect the phone and allow USB debugging, then try again.")
    if live.get("connection") != "usb":
        raise AdmissionRefused("Connect the phone by USB. A backup restarts ADB, which drops a Wi-Fi connection.")
    try:
        android_ownership.ensure_primary(phone, client)
    except ValueError as exc:
        raise AdmissionRefused(str(exc)) from exc

    scanned = next((row for row in (record.get("last_scan") or {}).get("users") or [] if row.get("user_id") == user_id), {})
    account = next((link for link in android_devices.linked_profiles()
                    if link["runtime"].get("device_serial") == phone and link["runtime"].get("android_user_id") == user_id), None)
    target = {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
              "user_name": scanned.get("name"), "profile_id": account and account["profile_id"],
              "profile_name": account and account["name"]}

    job_id = maintenance_jobs.new_id()
    holder = _holder(job_id)
    acquired, current = android_devices.hold_for_maintenance(phone, holder, attempt_id=job_id)
    if not acquired:
        raise PhoneBusy(_busy_reason(current))
    job = maintenance_jobs.create(MODULE, CAPTURE, target, f"Back up user {user_id} on {target['phone_label']}", job_id=job_id)
    staging = library.staging_dir(job_id)
    try:
        proc = _spawn(phone, user_id, staging)
    except Exception as exc:
        maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=f"The backup worker could not start: {exc}")
        library.discard_staging(job_id)
        phone_reservations.release(phone, holder)
        raise AdmissionRefused(f"The backup worker could not start: {exc}") from exc
    try:
        started = psutil.Process(proc.pid).create_time()
    except psutil.Error:
        started = None
    android_devices.attach_job_process(phone, holder, proc.pid)
    maintenance_jobs.update(job_id, worker_pid=proc.pid, worker_started=started,
                            started_at=maintenance_jobs.now(), stage="started")
    threading.Thread(target=_watch_process, args=(job_id, proc), name=f"pm-capture-{job_id}", daemon=True).start()
    return maintenance_jobs.get(job_id) or job


def _spawn(phone: str, user_id: int, staging) -> subprocess.Popen:
    from backend.services.automation_service import automation_worker_env
    return subprocess.Popen(
        [str(AUTOMATION_PYTHON), "-u", str(WORKER), CAPTURE, "--serial", phone, "--user", str(user_id), "--out", str(staging)],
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


def settle(job_id: str) -> dict[str, Any] | None:
    """Decides a finished worker's job from its result.json and frees the phone when that is safe."""
    with _finishing:
        job = maintenance_jobs.get(job_id)
        if job is None or job["state"] != maintenance_jobs.RUNNING:
            return job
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
            try:
                backup = library.register(job_id, archive, origin)
            except Exception as exc:  # noqa: BLE001
                phone_reservations.release(phone, holder, include_interrupted=True)
                return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED,
                                               error=f"The backup was taken but could not be saved: {exc}")
            library.discard_staging(job_id)
            phone_reservations.release(phone, holder, include_interrupted=True)
            return maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result={
                "backup_id": backup["id"], "filename": backup["filename"], "size": backup["size"],
                "warnings": origin.get("warnings") or []})
        library.discard_staging(job_id)
        phone_reservations.release(phone, holder, include_interrupted=True)
        return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=result.get("error") or "The backup failed.")


def reconcile() -> list[str]:
    """At startup: waits on workers that outlived the last run, settles the rest. Returns the
    job IDs still running."""
    waiting = []
    for job in maintenance_jobs.running():
        if job["operation"] != CAPTURE or job["module"] != MODULE:
            continue
        if job.get("worker_pid") and phone_reservations.process_alive(job["worker_pid"], job.get("worker_started")):
            waiting.append(job["id"])
            threading.Thread(target=_watch_pid, args=(job["id"], job["worker_pid"]),
                             name=f"pm-capture-{job['id']}", daemon=True).start()
        else:
            settle(job["id"])
    return waiting
