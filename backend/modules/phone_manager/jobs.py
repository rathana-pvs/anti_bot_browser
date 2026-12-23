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
- the worker waits for the backend to file its "Before restore" backup before it writes any data;
- success: the restore is recorded and, when the backup is not the linked account's own, that
  account is removed (it is kept only as the "Before restore" backup); the phone is released;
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
from pathlib import Path
from typing import Any

import psutil

from backend.config import AUTOMATION_PYTHON, AUTOMATION_RUNNER, ROOT_DIR
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import hybrid_library, identities, identity_import, library
from backend.modules.phone_manager.operations import capture as capture_op
from backend.modules.phone_manager.operations import restore as restore_op
from backend.services import android_devices, proxy_service
from backend.services.adb_client import AdbClient, AdbError

MODULE = "phone_manager"
CAPTURE = "capture"
RESTORE = "restore"
READ = "read"
OPERATIONS = (CAPTURE, RESTORE, READ)
SOURCES = ("phone_manager", "hybrid")
WORKER = AUTOMATION_RUNNER.with_name("phone_manager_worker.py")
CONTROLLER_LOCK = Path.home() / ".local" / "state" / "phone-manager" / "controller.lock"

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
        root = client.root_available(phone)
    except AdbError as exc:
        raise AdmissionRefused(f"The phone could not be checked for ADB root: {exc}") from exc
    if not root:
        raise AdmissionRefused("Manager can't get root on this phone right now, which it needs to read, back "
                               "up or restore a user. On LineageOS, turn on Developer options → Rooted debugging "
                               "(and off again when the work is done); a stock Pixel needs rooting with Magisk "
                               "first (Pixel images → Root). Nothing was changed.")
    try:
        android_ownership.ensure_primary(phone, client)
    except ValueError as exc:
        raise AdmissionRefused(str(exc)) from exc
    scanned = next((row for row in (record.get("last_scan") or {}).get("users") or [] if row.get("user_id") == user_id), {})
    if scanned.get("user_serial") is None:
        raise AdmissionRefused(f"Scan the phone again to verify Android user {user_id} before continuing.")
    account = linked_account(phone, user_id, scanned["user_serial"])
    return phone, record, scanned, account


def linked_account(phone: str, user_id: int, user_serial: int | None, links: list[dict] | None = None) -> dict | None:
    """The account linked to this Android user. Pass `links` (from `android_devices.linked_profiles()`)
    when looking up many users at once, so every account's config is read only once."""
    if user_serial is None:
        return None
    links = android_devices.linked_profiles() if links is None else links
    return next((link for link in links
                 if android_devices.matches_user(link["runtime"], phone, user_id, user_serial)), None)


def start_capture(serial: str, user_id: int, client: AdbClient | None = None) -> dict[str, Any]:
    """Admits and starts a backup capture of one Android user; returns the job."""
    client = client or AdbClient()
    phone, record, scanned, account = _admit(serial, user_id, client, "backed up")
    target = {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
              "user_name": scanned.get("name"), "user_serial": scanned["user_serial"],
              "profile_id": account and account["profile_id"],
              "profile_name": account and account["name"]}

    job_id = maintenance_jobs.new_id()
    return _launch(job_id, CAPTURE, target, f"Back up user {user_id} on {target['phone_label']}",
                   lambda staging: _spawn(CAPTURE, phone, user_id, staging, "--user-serial", str(scanned["user_serial"])))


def _launch(job_id: str, operation: str, target: dict, title: str, spawn, prepare=None) -> dict[str, Any]:
    """Reserves the phone, records the job and starts its worker. `prepare(staging)` runs after the
    phone is reserved and before the worker starts (a restore copies its source archive)."""
    phone = target["phone"]
    holder = _holder(job_id, operation)
    from backend.db.runtime import database_for, transaction_for
    database = database_for("accounts", maintenance_jobs.JOBS_FILE)

    def record_intent():
        return maintenance_jobs.create(MODULE, operation, target, title, job_id=job_id)

    options = {"on_acquired": record_intent} if database else {}
    acquired, current = android_devices.hold_for_maintenance(phone, holder, attempt_id=job_id, **options)
    if not acquired:
        raise PhoneBusy(_busy_reason(current))
    proc = None
    try:
        if not database:
            record_intent()
        staging = library.staging_dir(job_id)
        if prepare:
            prepare(staging)
        proc = spawn(staging)
        # The worker waits on stdin. EOF before this authorization means it exits
        # without touching the phone, even if the backend died just after spawn.
        started = psutil.Process(proc.pid).create_time()
        with transaction_for("accounts", maintenance_jobs.JOBS_FILE):
            maintenance_jobs.update(job_id, worker_pid=proc.pid, worker_started=started,
                                    started_at=maintenance_jobs.now(), stage="started")
            android_devices.attach_job_process(phone, holder, proc.pid)
        _reply(proc, "start")
    except Exception as exc:
        if proc is not None:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait()
        reason = str(exc) if isinstance(exc, AdmissionRefused) else f"The worker could not start: {exc}"
        maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=reason)
        library.discard_staging(job_id)
        phone_reservations.release(phone, holder)
        raise (exc if isinstance(exc, AdmissionRefused) else AdmissionRefused(reason)) from exc
    threading.Thread(target=_watch_process, args=(job_id, proc), name=f"pm-{operation}-{job_id}", daemon=True).start()
    return maintenance_jobs.get(job_id) or job


def _spawn(operation: str, phone: str, user_id: int, staging, *extra: str) -> subprocess.Popen:
    from backend.services.automation_service import automation_worker_env
    try:
        import fcntl
    except ImportError as exc:
        raise AdmissionRefused("Manager maintenance requires the controller lock provided on Linux.") from exc
    CONTROLLER_LOCK.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with CONTROLLER_LOCK.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PhoneBusy("Hybrid Phone Manager is controlling devices. Close it before starting maintenance.") from exc
        # The worker inherits the locked descriptor. The backend closes only its
        # copy, so a backend restart cannot release the running worker's lock.
        return subprocess.Popen(
            [str(AUTOMATION_PYTHON), "-u", str(WORKER), operation, "--serial", phone, "--user", str(user_id),
             "--out", str(staging), *extra],
            cwd=str(ROOT_DIR), env=automation_worker_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True, pass_fds=(lock.fileno(),))


def _reply(proc: subprocess.Popen, reply: str) -> None:
    proc.stdin.write(reply + "\n")
    proc.stdin.flush()


def _watch_process(job_id: str, proc: subprocess.Popen) -> None:
    """Feeds the worker's progress to the job, then settles the job when it exits."""
    try:
        for line in proc.stdout or []:
            line = line.strip()
            try:
                event = json.loads(line) if line.startswith("{") else None
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("event") == "progress":
                maintenance_jobs.progress(job_id, str(event.get("stage")), event.get("message"))
            elif event.get("event") == "snapshot-ready":
                job = maintenance_jobs.get(job_id)
                if job and job["operation"] == RESTORE:
                    snapshot_id, error = _file_snapshot(job)
                    _reply(proc, "snapshot-saved" if snapshot_id and not error else "snapshot-failed")
    except BrokenPipeError:
        pass  # The worker exited before it could receive the snapshot response.
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait()
        settle(job_id)


def _watch_pid(job_id: str, pid: int, started: float | None) -> None:
    """A worker from before a restart: no output to read, so wait for it to end."""
    while phone_reservations.process_alive(pid, started):
        time.sleep(0.5)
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
    if result is None:
        # ADB may still be root, or the user left started: keep the phone held for a look.
        phone_reservations.interrupt(phone, holder)
        return maintenance_jobs.finish(job_id, maintenance_jobs.INTERRUPTED,
                                       error="The read stopped without finishing. Check the phone, then free it on the Devices tab.")
    if result.get("status") != "succeeded":
        done = maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=result.get("error") or "The read failed.")
        phone_reservations.release(phone, holder, include_interrupted=True)
        library.discard_staging(job_id)
        return done
    found = result.get("identity") or {}
    if not _matches_result(target, found):
        done = maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error="The worker read a different user than requested.")
        phone_reservations.release(phone, holder, include_interrupted=True)
        library.discard_staging(job_id)
        return done
    identity = {"uid": found.get("uid"), "name": found.get("name")}
    account_change = _learned(phone, target, identity, library.READ, job_id)
    done = maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result={
        "identity": identity, "facebook_installed": found.get("facebook_installed", True),
        "account_change": account_change, "warnings": found.get("warnings") or []})
    phone_reservations.release(phone, holder, include_interrupted=True)
    library.discard_staging(job_id)
    return done


# --- restore ------------------------------------------------------------------------------------------

def resolve_source(source: str, backup_id: str) -> dict[str, Any]:
    """The backup a restore would use: where its archive is, its checksum, and whose it is."""
    if source == "phone_manager":
        backup = library.get(backup_id)
        if backup is None:
            raise NotFound("That backup is not in Manager's library.")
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
    raise AdmissionRefused("Choose a backup from Manager's library or Hybrid's library.")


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
    if scanned.get("user_serial") is None:
        raise AdmissionRefused(f"Scan the phone again to verify Android user {user_id} before continuing.")
    account = linked_account(phone, user_id, scanned["user_serial"])
    duplicate = holder_on_phone(phone, backup.get("account_uid"), user_id)
    owner = backup.get("account_uid") and identities.active_account_with(
        backup["account_uid"], except_profile=account["profile_id"] if account else None)
    return {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
            "user_serial": scanned["user_serial"],
            "user_name": scanned.get("name"),
            "backup": {key: backup[key] for key in ("source", "backup_id", "filename", "size", "account_name",
                                                       "account_uid", "kind")},
            # The active account that already is the backup's identity: no new account can be made for it.
            "identity_account": owner or None,
            # Another user of this phone already holds this identity: the restore is refused.
            "on_other_user": duplicate, "duplicate_refusal": duplicate and duplicate_refusal(duplicate, backup.get("account_name")),
            **restore_effect(backup, account)}


def holder_on_phone(phone: str, uid: str | None, user_id: int, *, skip: frozenset[int] = frozenset()) -> dict | None:
    """Another Android user of this phone that holds the Facebook identity `uid`: one the phone last
    showed it on, or one whose linked account is it. Users not in the phone's last scan, and those in
    `skip` (about to be overwritten), don't count. One phone holds each identity at most once."""
    if not uid:
        return None
    record = android_devices.load_store()["devices"].get(phone) or {}
    scanned = {(row.get("user_id"), row.get("user_serial")): row
               for row in (record.get("last_scan") or {}).get("users") or [] if row.get("user_serial") is not None}
    found = [(held["user_id"], held["user_serial"]) for held in library.current_holders(phone) if held["uid"] == uid]
    found += [(link["runtime"].get("android_user_id"), link["runtime"].get("android_user_serial"))
              for link in android_devices.linked_profiles()
              if android_devices.canonical_serial(link["runtime"].get("device_serial")) == phone
              and identities.account_uid(link["profile_id"]) == uid]
    for key in found:
        if key[0] != user_id and key[0] not in skip and key in scanned:
            return {"user_id": key[0], "user_name": scanned[key].get("name")}
    return None


def duplicate_refusal(holder: dict, name: str | None) -> str:
    who = f"\"{name}\"" if name else "This Facebook identity"
    where = holder.get("user_name") or f"User {holder['user_id']}"
    return (f"{who} is already on {where} (user {holder['user_id']}) of this phone. A phone holds each Facebook "
            "account once: restore it into that user, or clear that user first.")


NEW_ACCOUNT_PROXIES = ("fresh", "keep", "none")


def _new_account_plan(new_account: dict | None, backup: dict, account: dict | None, effect: dict) -> dict | None:
    """Checks the account a restore is to create for the identity it writes: {name, proxy, group}."""
    if not new_account or effect["same_identity"]:
        # The same identity keeps its account linked: there is nothing to make.
        return None
    name = str(new_account.get("name") or "").strip()
    if len(name) > 120 or any(ord(char) < 32 for char in name):
        raise AdmissionRefused("The new account's name must be at most 120 characters.")
    proxy = new_account.get("proxy") or "fresh"
    if proxy not in NEW_ACCOUNT_PROXIES:
        raise AdmissionRefused("Choose a fresh proxy, the replaced account's proxy, or none.")
    if proxy == "keep" and not (account and effect["detaches_account"]):
        raise AdmissionRefused("There is no replaced account whose proxy could be kept.")
    refusal = identities.owner_refusal(backup.get("account_uid"),
                                       except_profile=account["profile_id"] if account else None)
    if refusal:
        raise AdmissionRefused(f"{refusal} Restore without creating an account, or retire that account first.")
    group = ""
    if account:
        group = (identities._config(account["profile_id"]) or {}).get("group") or ""
    return {"name": name, "proxy": proxy, "group": group}


def start_restore(serial: str, user_id: int, source: str, backup_id: str, *, replace_account: bool = False,
                  new_account: dict | None = None, expected_user_serial: int | None = None,
                  client: AdbClient | None = None) -> dict[str, Any]:
    """Admits and starts restoring a backup into one Android user; returns the job. When the user is
    linked to an account and the backup is not that account's own, `replace_account` must be set:
    the person confirmed that the account will be removed. `new_account`
    ({name, proxy: fresh|keep|none}) makes an account of the restored identity on this user
    afterwards; an empty name takes the Facebook name."""
    client = client or AdbClient()
    phone, record, scanned, account = _admit(serial, user_id, client, "restored")
    if expected_user_serial is not None and scanned["user_serial"] != expected_user_serial:
        raise AdmissionRefused("This Android user changed after the preview. Reopen the restore and confirm the current user.")
    backup = resolve_source(source, backup_id)
    if backup["size"] > capture_op.MAX_COMPRESSED:
        raise AdmissionRefused("That backup is larger than 128 MiB.")
    duplicate = holder_on_phone(phone, backup.get("account_uid"), user_id)
    if duplicate:
        raise AdmissionRefused(duplicate_refusal(duplicate, backup.get("account_name")))
    effect = restore_effect(backup, account)
    if effect["detaches_account"] and not replace_account:
        raise AdmissionRefused(f"User {user_id} holds the account \"{account['name']}\". Confirm that restoring "
                               "another identity removes that account.")
    plan = _new_account_plan(new_account, backup, account, effect)
    target = {"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
              "user_name": scanned.get("name"), "user_serial": scanned.get("user_serial"),
              "profile_id": account and account["profile_id"], "profile_name": account and account["name"],
              "source": source, "backup_id": backup_id, "backup_filename": backup["filename"],
              "account_uid": backup["account_uid"], "account_name": backup["account_name"],
              "same_identity": effect["same_identity"],
              "detach_profile_id": account["profile_id"] if effect["detaches_account"] else None,
              "new_account": plan}

    def prepare(staging):
        copy = staging / restore_op.SOURCE_NAME
        try:
            shutil.copyfile(backup["path"], copy)
        except OSError as exc:
            _mark_broken(backup)
            raise AdmissionRefused(f"The backup file could not be read: {exc}") from exc
        copy.chmod(0o600)
        if library._sha256(copy) != backup["sha256"]:
            _mark_broken(backup)
            raise AdmissionRefused("The backup file no longer matches its recorded checksum; it was not restored.")

    extra = ("--user-serial", str(scanned["user_serial"])) if scanned.get("user_serial") is not None else ()
    job_id = maintenance_jobs.new_id()
    return _launch(job_id, RESTORE, target, f"Restore {backup['filename']} into user {user_id} on {target['phone_label']}",
                   lambda staging: _spawn(RESTORE, phone, user_id, staging, *extra), prepare)


def _mark_broken(source: dict[str, Any]) -> None:
    """A Phone Manager backup found unusable is marked broken; Hybrid's library is never written."""
    if source.get("source") == "phone_manager" and source.get("backup_id"):
        library.mark_broken(source["backup_id"])


# --- settling ---------------------------------------------------------------------------------------

def _learned(phone: str, target: dict, found: dict, how: str, job_id: str) -> dict | None:
    """What the phone was shown to hold on a user: recorded, filed as an identity, and applied to
    the account linked to that user (one identity per account; a changed identity holds it)."""
    library.observe(phone, target["user_id"], target.get("user_serial"), found.get("uid"), found.get("name"), how, job_id)
    if not found.get("uid"):
        return None
    library.upsert_identity(found["uid"], found.get("name"), how)
    return identities.apply_to_account(phone, target["user_id"], target.get("user_serial"), found["uid"], found.get("name"))


def _matches_result(target: dict, reported: dict) -> bool:
    expected = target.get("user_serial")
    return (reported.get("user_id") == target["user_id"]
            and (expected is None or reported.get("user_serial") == expected))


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
        if not _matches_result(job["target"], reported):
            library.discard_staging(job_id)
            phone_reservations.release(phone, holder, include_interrupted=True)
            return maintenance_jobs.finish(job_id, maintenance_jobs.FAILED,
                                           error="The backup came from a different user than requested; it was not saved.")
        # What the job was started for is authoritative; the worker adds what it read on the phone.
        origin = {**reported, **job["target"]}
        archive = staging / capture_op.ARCHIVE_NAME
        found = identities.identity_in_archive(archive)
        try:
            backup = library.register(job_id, archive, origin, identity_uid=found["uid"], identity_name=found["name"])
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


def _file_snapshot(job: dict[str, Any]) -> tuple[str | None, str | None]:
    """Registers the verified rollback archive, preserving the staged link for the worker."""
    job_id, target = job["id"], job["target"]
    staging = library.LIBRARY_DIR / "staging" / job_id
    snapshot = restore_op.read_snapshot(staging)
    if not snapshot or not snapshot.get("had_data"):
        return None, None
    if not _matches_result(target, snapshot) or not snapshot.get("sha256"):
        return None, "The previous data could not be filed because the snapshot did not match the verified Android user."
    archive = staging / restore_op.SNAPSHOT_NAME
    try:
        before = identities.identity_in_archive(archive)
        backup = library.register(
            job_id, archive, {**target, "user_serial": snapshot.get("user_serial")},
            kind=library.KIND_BEFORE_RESTORE, note=f"Before restoring {target.get('backup_filename')}",
            identity_uid=before["uid"], identity_name=before["name"], preserve_source=True, expected_sha256=snapshot["sha256"])
        if before["uid"]:
            library.upsert_identity(before["uid"], before["name"], "capture")
        return backup["id"], None
    except Exception as exc:  # noqa: BLE001
        return None, f"The previous data could not be filed; it stays in {staging}: {exc}"


def _drop_empty_snapshot(snapshot_id: str | None) -> str | None:
    """After a restore that worked: a "Before restore" backup with no Facebook login holds no account
    to come back to, so it is deleted instead of sitting in the Library as an unidentified backup.
    Returns the id still kept, if any. Never raises: the restore itself succeeded."""
    if not snapshot_id:
        return None
    try:
        backup = library.get(snapshot_id)
        if not backup or backup.get("identity_uid") or identities.archive_has_login(library.archive_path(backup)):
            return snapshot_id
        return None if snapshot_id in library.delete_backups([snapshot_id])["deleted"] else snapshot_id
    except Exception as exc:  # noqa: BLE001
        print(f"[Phone Manager] Kept the empty before-restore backup {snapshot_id}: {exc}")
        return snapshot_id


def _settle_restore(job: dict[str, Any]) -> dict[str, Any] | None:
    job_id, target = job["id"], job["target"]
    phone, holder = target["phone"], _holder(job_id, RESTORE)
    staging = library.LIBRARY_DIR / "staging" / job_id
    result = restore_op.read_result(staging)
    state = restore_op.read_state(staging) or {}

    # Idempotent for the new workers and a recovery path for jobs from earlier versions.
    snapshot_id, snapshot_error = _file_snapshot(job)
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
        if not _matches_result(target, restored):
            return finish(maintenance_jobs.FAILED, keep_held=True,
                          error="The worker reported restoring a different user than requested. Check the phone.")
        detached = False
        if target.get("detach_profile_id") and target.get("user_serial") is not None:
            detached = android_devices.detach_from_user(
                target["detach_profile_id"],
                f"User {target['user_id']} on {target['phone_label']} was restored from {target.get('backup_filename')}",
                binding=(phone, target["user_id"], target["user_serial"]))
        account_change = _learned(phone, target, written, library.RESTORED, job_id)
        created, create_error = _create_restored_account(target, written, detached)
        # The replaced account stays only as its "Before restore" backup: no account is kept on hold.
        removed = detached and android_devices.remove_detached_account(target["detach_profile_id"])
        snapshot_id = _drop_empty_snapshot(snapshot_id)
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
            "removed_profile": bool(removed),
            "created_profile_id": created and created["id"], "created_profile_name": created and created["name"],
            "create_error": create_error, "warnings": restored.get("warnings") or []})
    if result.get("archive_invalid"):
        # The backup itself is unusable (not the phone): its identity is offered Use original.
        _mark_broken(target)
    return finish(maintenance_jobs.FAILED, keep_held=bool(result.get("rollback_failed")),
                  error=result.get("error") or "The restore failed.",
                  result_fields={"data_changed": bool(result.get("data_changed"))})


def _create_restored_account(target: dict, written: dict, detached: bool) -> tuple[dict | None, str | None]:
    """Makes the account the person asked for when starting the restore: the restored identity on
    the same user. Returns (account, None), or (None, why not). Never raises: the restore itself
    succeeded and is recorded either way."""
    plan = target.get("new_account")
    phone, user_id = target["phone"], target["user_id"]
    if not plan or target.get("user_serial") is None:
        return None, None
    if target.get("detach_profile_id") and not detached:
        return None, "The replaced account could not be unlinked, so no new account was made."
    if linked_account(phone, user_id, target["user_serial"]) is not None:
        return None, "This user is already linked to an account, so no new account was made."
    old = target.get("detach_profile_id")
    kept = proxy_service.held_proxy_id(old) if plan["proxy"] == "keep" and old else None
    if kept:
        # The proxy goes with the user to the new identity; the old account keeps none.
        proxy_service.release_proxy(old)
        android_devices.set_reserved_proxy(old, None)
    try:
        created = android_devices.import_user(phone, user_id, plan["name"] or (written.get("name") or ""),
                                              plan.get("group") or "", kept, auto_proxy=plan["proxy"] == "fresh")
    except Exception as exc:  # noqa: BLE001 — reported with the restore's result
        if kept:
            proxy_service.restore_hold(old, kept)
            android_devices.set_reserved_proxy(old, proxy_service.pool_by_id().get(kept))
        return None, f"Restored, but the new account could not be made: {exc}"
    return created, None


def reconcile() -> list[str]:
    """At startup: waits on workers that outlived the last run, settles the rest. Returns the
    job IDs still running."""
    waiting = []
    for job in maintenance_jobs.running():
        if job["module"] != MODULE:
            continue
        if job["operation"] == identity_import.OPERATION:
            identity_import.reconcile(job["id"])
            continue
        if job["operation"] not in OPERATIONS:
            continue
        target = job["target"]
        reservation = phone_reservations.holder(target["phone"]) or {}
        worker = (job.get("worker_pid"), job.get("worker_started"))
        if reservation.get("holder") == _holder(job["id"], job["operation"]) and reservation.get("pid") is not None:
            worker = (reservation["pid"], reservation.get("pid_started"))
        if phone_reservations.process_alive(*worker):
            waiting.append(job["id"])
            threading.Thread(target=_watch_pid, args=(job["id"], *worker),
                             name=f"pm-{job['operation']}-{job['id']}", daemon=True).start()
        else:
            settle(job["id"])
    return waiting
