"""Logins left on phones by deleted accounts.

Deleting an account removes only this PC's record: its Android user stays logged in to Facebook
with nothing managing it. A leftover is an Android user (not the owner) whose last reading holds a
Facebook identity while no account, active or unlinked, is on that user.
"""
from __future__ import annotations

from typing import Any

from backend.modules.phone_manager import library
from backend.services import android_devices
from backend.services.android_devices import CONTROL_USER_ID


def _scanned_users(phone: str) -> dict[int, int | None]:
    record = android_devices.load_store()["devices"].get(phone) or {}
    return {row["user_id"]: row.get("user_serial")
            for row in (record.get("last_scan") or {}).get("users") or [] if isinstance(row.get("user_id"), int)}


def _has_account(phone: str, user_id: int) -> bool:
    """Any account on this phone user, active or unlinked, counts: its user is not left over."""
    return any(android_devices.canonical_serial(link["runtime"].get("device_serial")) == phone
               and link["runtime"].get("android_user_id") == user_id for link in android_devices.linked_profiles())


def find(phone: str | None = None) -> list[dict[str, Any]]:
    """Every leftover login on phones, as of each phone's last scan and Phone Manager's last reading."""
    names = {row["uid"]: row["name"] for row in library.identities()}
    found = []
    for held in library.current_holders(phone):
        serial, user_id = held["phone"], held["user_id"]
        if not held["uid"] or user_id == CONTROL_USER_ID:
            continue
        scanned = _scanned_users(serial)
        # A user gone from the phone, or created again under the same ID, holds nothing of it any more.
        if user_id not in scanned or (held["user_serial"] is not None and scanned[user_id] is not None
                                      and scanned[user_id] != held["user_serial"]):
            continue
        if _has_account(serial, user_id):
            continue
        found.append({"phone": serial, "user_id": user_id, "user_serial": held["user_serial"], "uid": held["uid"],
                      "name": held["name"] or names.get(held["uid"]), "seen_at": held["at"]})
    return sorted(found, key=lambda row: (row["phone"], row["user_id"]))
