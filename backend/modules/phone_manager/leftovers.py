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


def _scanned_users(record: dict) -> dict[int, int | None]:
    return {row["user_id"]: row.get("user_serial")
            for row in (record.get("last_scan") or {}).get("users") or [] if isinstance(row.get("user_id"), int)}


def find(phone: str | None = None) -> list[dict[str, Any]]:
    """Every leftover login on phones, as of each phone's last scan and Phone Manager's last reading."""
    holders = [held for held in library.current_holders(phone, include_identity_name=True)
               if held["uid"] and held["user_id"] != CONTROL_USER_ID]
    if not holders:
        return []

    devices = android_devices.load_store()["devices"]
    scanned_by_phone = {serial: _scanned_users(devices.get(serial) or {})
                        for serial in {held["phone"] for held in holders}}
    candidates = []
    for held in holders:
        serial, user_id = held["phone"], held["user_id"]
        scanned = scanned_by_phone[serial]
        # A user gone from the phone, or created again under the same ID, holds nothing of it any more.
        if user_id not in scanned or (held["user_serial"] is not None and scanned[user_id] is not None
                                      and scanned[user_id] != held["user_serial"]):
            continue
        candidates.append(held)
    if not candidates:
        return []

    # Any account on this phone user counts, including unlinked accounts.
    linked_users = set()
    for link in android_devices.linked_profiles(devices=devices):
        runtime = link["runtime"]
        serial = android_devices.canonical_serial(runtime.get("device_serial"), devices=devices)
        linked_users.add((serial, runtime.get("android_user_id")))

    found = []
    for held in candidates:
        serial, user_id = held["phone"], held["user_id"]
        if (serial, user_id) in linked_users:
            continue
        found.append({"phone": serial, "user_id": user_id, "user_serial": held["user_serial"], "uid": held["uid"],
                      "name": held["name"] or held["identity_name"], "seen_at": held["at"]})
    return sorted(found, key=lambda row: (row["phone"], row["user_id"]))
