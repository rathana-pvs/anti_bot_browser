"""Logins that deleted accounts left on phone users."""
import json

import pytest

from backend.modules.phone_manager import leftovers, library
from backend.services import android_devices

UID = "61593023942514"


@pytest.fixture
def phone(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    root.mkdir()
    monkeypatch.setattr(android_devices, "PROFILES_DIR", root)
    store = {"devices": {"PIXEL": {"last_scan": {"users": [{"user_id": 0, "user_serial": 0},
                                                            {"user_id": 11, "user_serial": 13}]}}}}
    monkeypatch.setattr(android_devices, "load_store", lambda: store)
    library.reset_for_tests(tmp_path / "phone_manager")
    return type("Env", (), {"root": root, "store": store})


def add_account(root, user_id=11, user_serial=13, detached=False, device_serial="PIXEL"):
    (root / "profile_020").mkdir()
    runtime = {"kind": "android_user", "device_serial": device_serial, "android_user_id": user_id, "android_user_serial": user_serial}
    if detached:
        runtime["detached"] = {"since": "2026-12-15T00:00:00", "reason": "gone"}
    (root / "profile_020" / "config.json").write_text(json.dumps({"id": "profile_020", "runtime": runtime}))


def test_a_user_holding_a_login_without_an_account_is_a_leftover(phone):
    library.observe("PIXEL", 11, 13, UID, "Adam Richard", "restored")
    [found] = leftovers.find()
    assert (found["phone"], found["user_id"], found["uid"], found["name"]) == ("PIXEL", 11, UID, "Adam Richard")


@pytest.mark.parametrize("case", ["account", "alias account", "unlinked account", "owner", "no login", "user gone", "user recreated"])
def test_what_is_not_a_leftover(phone, case):
    user_id, serial, uid = 11, 13, UID
    if case == "account":
        add_account(phone.root)
    elif case == "alias account":
        alias = "192.0.2.1:5555"
        phone.store["devices"]["PIXEL"]["aliases"] = [alias]
        add_account(phone.root, device_serial=alias)
    elif case == "unlinked account":
        add_account(phone.root, detached=True)
    elif case == "owner":
        user_id, serial = 0, 0
    elif case == "no login":
        uid = None
    elif case == "user gone":
        phone.store["devices"]["PIXEL"]["last_scan"]["users"].pop()
    else:
        phone.store["devices"]["PIXEL"]["last_scan"]["users"][1]["user_serial"] = 14
    library.observe("PIXEL", user_id, serial, uid, None, "restored")
    assert leftovers.find() == []


def test_leftovers_reuse_device_store_and_fall_back_to_library_names(phone, monkeypatch):
    phone.store["devices"]["PIXEL"]["last_scan"]["users"].append({"user_id": 12, "user_serial": 14})
    library.upsert_identity(UID, "Library name", "read")
    library.observe("PIXEL", 11, 13, UID, None, "read")
    library.observe("PIXEL", 12, 14, UID, "Observed name", "read")
    reads = 0

    def load_store():
        nonlocal reads
        reads += 1
        return phone.store

    monkeypatch.setattr(android_devices, "load_store", load_store)

    assert [(row["user_id"], row["name"]) for row in leftovers.find("PIXEL")] == [
        (11, "Library name"), (12, "Observed name"),
    ]
    assert reads == 1
