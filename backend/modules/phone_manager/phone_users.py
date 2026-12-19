"""The Android users on one phone, with who each is known to hold, and what "Back up all" and
"Clean all users" would do with each.

Who a user holds comes from Hybrid's records and Phone Manager's own observations (a read, a
backup, a restore, a clean); Phone Manager's are newer evidence and count only for the same user
serial. The rules for the "all" runs:

- Back up all backs up every user that may hold a Facebook login, including users nothing is
  known about (a backup also reads who is logged in). A user known to hold no login is skipped,
  and with `only_missing`, so is one whose identity already has a backup.
- Clean cleans a user only when nothing can be lost: it is known to hold no login, or every
  identity known on it (the one seen on the phone and its account's) has at least one backup, of
  any age, here or in Hybrid's library. A user nothing is known about is skipped until it is read.
  An account here that lives on a cleaned user is deleted and its proxy freed.
- The owner (user 0) and users the last scan didn't verify are never touched.
"""
from __future__ import annotations

from typing import Any

from backend.modules.phone_manager import hybrid_library, identities, jobs, library
from backend.services import android_devices

CLEAN = "clean"
BACKUP = "backup"
SKIP = "skip"


def listing(serial: str) -> dict[str, Any]:
    """Each Android user on the phone with its recorded identity and its account on this PC. Users
    Hybrid knows of but the last scan did not find are listed too, marked as not seen."""
    phone = android_devices.canonical_serial(serial)
    record = android_devices.load_store()["devices"].get(phone)
    if record is None:
        raise jobs.NotFound("Device not found")
    try:
        recorded = hybrid_library.identities_for_phone({phone, *record.get("aliases", [])})
        library_available = True
    except hybrid_library.LibraryUnavailable:
        recorded, library_available = {}, False  # the users are still listed, without recorded identities
    scanned = (record.get("last_scan") or {}).get("users") or []
    serials = {user["user_id"]: user.get("user_serial") for user in scanned}
    for held in library.current_holders(phone):
        if held["user_id"] in serials and (held["user_serial"] is None or serials[held["user_id"]] != held["user_serial"]):
            continue
        current = recorded.get(held["user_id"])
        if current is None or (current.get("recorded_at") or 0) <= held["at"]:
            recorded[held["user_id"]] = {"uid": held["uid"], "name": held["name"], "source": f"pm_{held['how']}",
                                         "status": "success", "recorded_at": held["at"], "binding_status": "observed"}

    links = android_devices.linked_profiles()  # read every account once, not once per user

    def account(user_id: int, identity: dict | None) -> dict | None:
        link = jobs.linked_account(phone, user_id, serials.get(user_id), links)
        if not link:
            return None
        uid = identities.account_uid(link["profile_id"])
        seen = identity and identity.get("binding_status") == "observed" and identity.get("uid")
        return {"profile_id": link["profile_id"], "name": link["name"], "facebook_uid": uid,
                "mismatch": bool(uid and seen and seen != uid)}

    users = []
    for user in scanned:
        identity = recorded.pop(user["user_id"], None)
        users.append({"user_id": user["user_id"], "name": user.get("name"), "user_serial": user.get("user_serial"),
                      "seen_in_last_scan": True, "identity": identity, "account": account(user["user_id"], identity)})
    users += [{"user_id": user_id, "name": None, "user_serial": None, "seen_in_last_scan": False,
               "identity": identity, "account": None} for user_id, identity in sorted(recorded.items())]
    return {"serial": phone, "scanned_at": (record.get("last_scan") or {}).get("scanned_at"),
            "library_available": library_available, "users": users}


def _backed_up(uids: set[str]) -> set[str]:
    found = library.uids_with_backups(uids)
    try:
        found |= hybrid_library.uids_with_backups(uids - found)
    except hybrid_library.LibraryUnavailable:
        pass  # only Phone Manager's own backups count then
    return found


def _known_uids(user: dict[str, Any]) -> set[str]:
    return {uid for uid in ((user["identity"] or {}).get("uid"), (user["account"] or {}).get("facebook_uid")) if uid}


def _holds_nothing(user: dict[str, Any]) -> bool:
    """True when the phone was last seen holding no Facebook login on this user. Phone Manager's own
    reading (a read, or a clean that kept the account) is trusted even when an account here still
    names an identity; Hybrid's older records count only when no account does."""
    identity = user["identity"]
    if not identity or identity.get("uid") or identity.get("source") == "restore-failed":
        return False
    return str(identity.get("source", "")).startswith("pm_") or not _known_uids(user)


def _label(user: dict[str, Any]) -> str | None:
    identity, account = user["identity"] or {}, user["account"] or {}
    return identity.get("name") or account.get("name") or identity.get("uid") or account.get("facebook_uid")


def plan(serial: str, operation: str, *, only_missing: bool = True) -> dict[str, Any]:
    """What Back up all (`backup`) or Clean all (`clean`) would do with each user, for the
    confirmation and for the run itself. Each row: user_id, user_serial, name, identity (a label),
    account ({profile_id, name} or None), action ("backup", "clean" or "skip") and reason."""
    if operation not in (BACKUP, CLEAN):
        raise ValueError(f"Unknown operation {operation!r}")
    found = listing(serial)
    candidates = [user for user in found["users"] if user["seen_in_last_scan"]
                  and user["user_id"] != android_devices.CONTROL_USER_ID]
    backed_up = _backed_up(set().union(*(_known_uids(user) for user in candidates)))
    rows = []
    for user in candidates:
        uids = _known_uids(user)
        missing = uids - backed_up
        action, reason = operation, None
        if user["user_serial"] is None:
            action, reason = SKIP, "Not verified: scan the phone again"
        elif operation == BACKUP:
            if _holds_nothing(user):
                action, reason = SKIP, "No Facebook account"
            elif only_missing and uids and not missing:
                action, reason = SKIP, "Already backed up"
        elif _holds_nothing(user):
            reason = "No Facebook account"
        elif not uids:
            action, reason = SKIP, "Not read yet: read it first"
        elif missing:
            action, reason = SKIP, "No backup: back it up first"
        account = user["account"]
        rows.append({"user_id": user["user_id"], "user_serial": user["user_serial"], "name": user["name"],
                     "identity": _label(user), "account": account and {"profile_id": account["profile_id"],
                                                                       "name": account["name"]},
                     "action": action, "reason": reason})
    return {"serial": found["serial"], "operation": operation, "scanned_at": found["scanned_at"],
            "library_available": found["library_available"], "users": rows}
