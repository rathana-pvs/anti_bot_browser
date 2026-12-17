"""Set up account: make the account of an Android user that already holds a Facebook login, from
what the phone showed on it, with no new sign-in.

After a backup is restored into a user (or a read found someone logged in), the phone holds the
identity but no account on this PC is linked to the user. This creates that account: named after the
Facebook name, with the identity's UID, a free proxy from the pool, and (when Page Manager lists the
identity as admin of exactly one Page) working as that Page. The usual setup is started by the caller.

The ordinary rules stay: one identity is one account (`android_devices.import_user` refuses a UID that
is already an account), and the per-proxy limit decides whether a proxy is free.
"""
from __future__ import annotations

from typing import Any

from backend.modules.phone_manager import identities, jobs
from backend.services import android_devices


def _scanned_serial(phone: str, user_id: int) -> int | None:
    record = android_devices.load_store()["devices"].get(phone)
    if record is None:
        raise jobs.NotFound("Device not found")
    user = next((row for row in ((record.get("last_scan") or {}).get("users") or [])
                 if row.get("user_id") == user_id), None)
    if user is None:
        raise jobs.AdmissionRefused("This Android user was not found in the last scan. Scan the phone again.")
    return user.get("user_serial")


def set_up(serial: str, user_id: int) -> dict[str, Any]:
    """Creates the account for the identity the phone last showed on this user; returns
    {profile, page_id}. Raises AdmissionRefused when nothing is known to be logged in there, the
    user already has an account, or the identity is already an account."""
    phone = android_devices.canonical_serial(serial)
    if user_id == android_devices.CONTROL_USER_ID:
        raise jobs.AdmissionRefused("The phone owner (user 0) is the control user and cannot hold an account.")
    user_serial = _scanned_serial(phone, user_id)
    if user_serial is None:
        raise jobs.AdmissionRefused("Scan the phone again to verify this Android user first.")
    if jobs.linked_account(phone, user_id, user_serial):
        raise jobs.AdmissionRefused("This Android user already has an account.")
    held = identities.identity_on_user(phone, user_id, user_serial)
    if not held or not held.get("uid"):
        raise jobs.AdmissionRefused("No Facebook login is known on this user. Restore a backup into it or read it first.")
    refusal = identities.owner_refusal(held["uid"])
    if refusal:
        raise jobs.AdmissionRefused(refusal)
    try:
        profile = android_devices.import_user(phone, user_id, "", auto_proxy=True)
    except android_devices.IdentityTaken as error:
        raise jobs.AdmissionRefused(str(error)) from error
    except (ValueError, android_devices.DeviceNotFound) as error:
        raise jobs.AdmissionRefused(str(error)) from error
    return {"profile": profile, "page_id": _work_as_its_page(profile["id"], held["uid"])}


def _work_as_its_page(profile_id: str, uid: str) -> str | None:
    """Sets the new account to work as the one Page its identity is an admin of. With several
    Pages none is picked: they still show beside the user, and the person chooses."""
    try:
        from backend.modules.page_manager import library as page_library, pages
        found = page_library.pages_by_admin({uid}).get(uid) or []
        if len(found) != 1:
            return None
        pages.set_working_page(profile_id, found[0]["page_id"])
        return found[0]["page_id"]
    except Exception as error:  # The account exists either way; the Page can be set by hand.
        print(f"[Phone Manager] Could not set the Page of account {profile_id}: {error}")
        return None
