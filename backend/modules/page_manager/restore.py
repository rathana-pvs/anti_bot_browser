"""Bring a Page admin back from a backup: restore its identity into an Android user.

An admin that exists only in a backup can't post or keep the Page safe. This restores that backup
with Phone Manager's own restore job. A user linked to an account is that account's: restoring
another identity there replaces it (the account is removed and lives on only as the "Before restore"
backup), so the person must confirm that with `replace_account`. Everything the restore job does
stays as it is: the phone's reservation, the ADB root rule, the "Before restore" snapshot, and its
identity check.

When the job has finished (`settle`), and only when the phone showed the admin's own UID on the
user, an account is created for that user and set to work as the Page. Anything else is left for
the person, with the reason.
"""
from __future__ import annotations

import inspect
import threading
import time
from typing import Any

from backend.modules.page_manager import library
from backend.modules.page_manager.library import PageError
from backend.services import android_devices

RUNNING, LINKED, FAILED, ATTENTION = "running", "linked", "failed", "needs_attention"
WATCH_SECONDS = 15
_watcher: threading.Thread | None = None
_watch_lock = threading.Lock()
_watch_stop = threading.Event()


def _phone_manager():
    from backend.modules.phone_manager import identities, jobs
    return jobs, identities


def _timestamp(value: Any) -> float | None:
    from backend.modules.page_manager.pages import _timestamp as stamp
    return stamp(value)


def backups_for(uid: str) -> list[dict[str, Any]]:
    """Every backup of this identity in the two libraries, newest first."""
    found: list[dict[str, Any]] = []
    try:
        from backend.modules.phone_manager import library as phone_library
        for row in phone_library.listing():
            if row.get("identity_uid") == uid:
                found.append({"source": "phone_manager", "backup_id": row["id"], "filename": row["filename"],
                              "size": row["size"], "created": _timestamp(row.get("created")),
                              "kind": row.get("kind") or "backup",
                              "from": " · ".join(str(part) for part in (row.get("phone_label"), row.get("user_name")) if part)})
    except Exception as error:
        print(f"[Page Manager] Could not read Phone Manager backups: {error}")
    try:
        from backend.modules.phone_manager import hybrid_library
        if hybrid_library.status().get("available"):
            for row in hybrid_library.listing()["backups"]:
                if row.get("account_uid") == uid:
                    found.append({"source": "hybrid", "backup_id": row["id"], "filename": row["filename"],
                                  "size": row["size"], "created": _timestamp(row.get("uploaded")), "kind": "backup",
                                  "from": "Hybrid"})
    except Exception as error:
        print(f"[Page Manager] Could not read Hybrid backups: {error}")
    return sorted(found, key=lambda row: row["created"] or 0, reverse=True)


def restorable_users() -> list[dict[str, Any]]:
    """Android users a restore may write into: in the phone's last scan, verified (a user serial),
    not the phone owner. `account` is the account linked to the user ({profile_id, name}), if any:
    restoring there replaces it. `holds_owner` is the other active account ({profile_id, name}) that is
    the identity the phone showed on this user, if any: a restore overwrites that login on this user only
    (its data is saved first as a "Before restore" backup); the other account is not touched."""
    jobs, identities = _phone_manager()
    links = android_devices.linked_profiles()
    rows = []
    for phone, record in sorted(android_devices.load_store().get("devices", {}).items()):
        for user in ((record.get("last_scan") or {}).get("users") or []):
            user_id, serial = user.get("user_id"), user.get("user_serial")
            if user_id in (None, android_devices.CONTROL_USER_ID) or serial is None:
                continue
            linked = jobs.linked_account(phone, user_id, serial, links)
            holds = identities.uid_on_user(phone, user_id, serial)
            owner = android_devices.identity_owner(holds) if holds else None
            if owner and linked and owner.get("profile_id") == linked["profile_id"]:
                owner = None
            rows.append({"phone": phone, "phone_label": record.get("label") or phone, "user_id": user_id,
                         "user_serial": serial, "user_name": user.get("name"), "holds_uid": holds,
                         "holds_owner": {"profile_id": owner["profile_id"], "name": owner["name"]} if owner else None,
                         "account": {"profile_id": linked["profile_id"], "name": linked["name"]} if linked else None})
    return rows


def _admin_row(page_id: str, uid: str) -> dict[str, Any]:
    page = next((page for page in library.pages() if page["page_id"] == page_id), None)
    if page is None:
        raise PageError("That Page is not in Page Manager.")
    row = next((row for row in page["admin_rows"] if row["uid"] == uid and not row["removed_at"]), None)
    if row is None:
        raise PageError("That identity is not an admin of this Page.")
    owner = android_devices.identity_owner(uid)
    if owner:
        raise PageError(f"This admin is already the account \"{owner['name']}\"; there is nothing to restore.")
    if any(record["uid"] == uid for record in library.restores(state=RUNNING)):
        raise PageError("A restore of this admin is already running.")
    return {**row, "page_name": page["name"]}


def options(page_id: str, uid: str) -> dict[str, Any]:
    """What a restore of this admin can use: its backups (newest first) and the Android users."""
    _admin_row(page_id, uid)
    return {"backups": backups_for(uid), "users": restorable_users()}


def start(page_id: str, uid: str, *, source: str, backup_id: str, phone: str, user_id: int, user_serial: int,
          account_name: str, replace_account: bool = False) -> dict[str, Any]:
    """Starts Phone Manager's restore of this admin's backup into a user; returns the job. A user with
    an account needs `replace_account`: that account is removed once the restore succeeds."""
    admin = _admin_row(page_id, uid)
    name = " ".join((account_name or "").split())
    if not name or len(name) > 120:
        raise PageError("Give the account that will be created a name (up to 120 characters).")
    jobs, _ = _phone_manager()
    phone = android_devices.canonical_serial(phone)
    user = next((row for row in restorable_users() if row["phone"] == phone and row["user_id"] == user_id), None)
    if user is None or user["user_serial"] != user_serial:
        raise PageError("That Android user can't be used any more, or changed since the list was shown. Scan the phone and try again.")
    if user["account"] and not replace_account:
        raise PageError(f"User {user.get('user_name') or user_id} holds the account \"{user['account']['name']}\". "
                        "Confirm that restoring there replaces it.")
    try:
        backup = jobs.resolve_source(source, backup_id)
    except jobs.AdmissionRefused as error:
        raise PageError(str(error)) from error
    if backup.get("account_uid") != uid:
        raise PageError("That backup is not this admin's identity.")
    kwargs: dict[str, Any] = {"replace_account": bool(user["account"])}
    if "expected_user_serial" in inspect.signature(jobs.start_restore).parameters:
        kwargs["expected_user_serial"] = user_serial
    try:
        job = jobs.start_restore(phone, user_id, source, backup_id, **kwargs)
    except jobs.AdmissionRefused as error:
        raise PageError(str(error)) from error
    library.add_restore({"job_id": job["id"], "page_id": page_id, "uid": uid, "phone": phone, "user_id": user_id,
                         "user_serial": user_serial, "account_name": name, "state": RUNNING, "message": None,
                         "profile_id": None, "created": time.time(), "settled": None})
    print(f"[Page Manager] Restoring admin {uid} of {admin['page_name']} into user {user_id} on {phone} (job {job['id']})")
    watch()
    return job


def watch() -> None:
    """Settles running restores in the background, every WATCH_SECONDS, until none is left. The
    Pages screen also settles them whenever it reads the Pages."""
    global _watcher
    with _watch_lock:
        if _watcher is not None and _watcher.is_alive():
            return
        _watch_stop.clear()

        def run() -> None:
            while not _watch_stop.wait(WATCH_SECONDS):
                try:
                    settle()
                    if not library.restores(state=RUNNING):
                        return
                except Exception as error:
                    print(f"[Page Manager] Could not settle restores: {error}")
        _watcher = threading.Thread(target=run, name="page-manager-restores", daemon=True)
        _watcher.start()


def watch_if_running() -> None:
    """At startup: a restore still running from before keeps being settled."""
    try:
        if library.restores(state=RUNNING):
            watch()
    except Exception as error:
        print(f"[Page Manager] Could not check for running restores: {error}")


def stop_watching() -> None:
    with _watch_lock:
        watcher = _watcher
        _watch_stop.set()
    if watcher is not None:
        watcher.join()


def settle() -> list[dict[str, Any]]:
    """Finishes the restores whose job has ended: on success with the admin's own UID on the user,
    creates the account and sets it to work as the Page. Returns the records settled now."""
    from backend.core.jobs import maintenance_jobs
    from backend.modules.page_manager import pages
    jobs, identities = _phone_manager()
    settled = []
    for record in library.restores(state=RUNNING):
        job = maintenance_jobs.get(record["job_id"])
        if job is not None and job["state"] == maintenance_jobs.RUNNING:
            continue
        state, message, profile_id = _outcome(record, job, jobs, identities, maintenance_jobs, pages)
        library.settle_restore(record["job_id"], state, message, profile_id)
        settled.append({**record, "state": state, "message": message, "profile_id": profile_id})
    return settled


def _outcome(record, job, jobs, identities, maintenance_jobs, pages) -> tuple[str, str | None, str | None]:
    if job is None:
        return FAILED, "The restore job is no longer known.", None
    if job["state"] != maintenance_jobs.SUCCEEDED:
        return FAILED, job.get("error") or "The restore did not finish.", None
    written = ((job.get("result") or {}).get("identity") or {}).get("uid")
    shown = identities.uid_on_user(record["phone"], record["user_id"], record["user_serial"])
    found = shown or written
    if found != record["uid"]:
        return ATTENTION, (f"The user now holds identity {found or 'unknown'}, not this admin's. "
                           "No account was created."), None
    account = jobs.linked_account(record["phone"], record["user_id"], record["user_serial"])
    if account is None:
        try:
            # Like Phone Manager's Set up account: a proxy from the pool, never the phone's own internet.
            created = android_devices.import_user(record["phone"], record["user_id"], record["account_name"],
                                                  require_proxy=True)
        except android_devices.PhoneProxyUnavailable as error:
            return ATTENTION, (f"Restored, but no account was created: {error} Then add the user from its phone "
                               "with Set up account."), None
        except (ValueError, android_devices.DeviceNotFound) as error:
            return ATTENTION, f"Restored, but the account could not be created: {error}", None
        profile_id = created["id"]
    else:
        profile_id = account["profile_id"]
    if identities.account_uid(profile_id) != record["uid"]:
        return ATTENTION, "Restored, but the account's identity could not be confirmed. Read the user on the phone.", profile_id
    try:
        pages.set_working_page(profile_id, record["page_id"])
    except PageError as error:
        return ATTENTION, f"Restored, but the account could not be set to work as the Page: {error}", profile_id
    return LINKED, None, profile_id


def latest_by_admin() -> dict[tuple[str, str], dict[str, Any]]:
    """The newest restore of each (page, admin)."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for record in library.restores():
        latest.setdefault((record["page_id"], record["uid"]), record)
    return latest
