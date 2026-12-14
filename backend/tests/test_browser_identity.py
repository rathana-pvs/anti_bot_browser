"""The PC browser's identity: UID and acting Page read from its own cookie store."""
import hashlib
import json
import sqlite3

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402

from backend.modules.page_manager import library, pages  # noqa: E402
from backend.services import android_devices, browser_identity, facebook_page  # noqa: E402

UID, OTHER_UID, PAGE = "61500000000011", "61500000000022", "61500000000099"


def encrypt(host: str, value: str, version: int = 24) -> bytes:
    plain = (hashlib.sha256(host.encode()).digest() if version >= 24 else b"") + value.encode()
    pad = 16 - len(plain) % 16
    plain += bytes([pad]) * pad
    encryptor = Cipher(algorithms.AES(browser_identity._key()), modes.CBC(b" " * 16)).encryptor()
    return b"v10" + encryptor.update(plain) + encryptor.finalize()


@pytest.fixture
def env(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(android_devices, "PROFILES_DIR", profiles)
    monkeypatch.setattr(facebook_page, "PROFILES_DIR", profiles)
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "page_manager")
    monkeypatch.setattr(pages, "_health", lambda: {})
    monkeypatch.setattr(pages, "_backups", lambda: {})
    monkeypatch.setattr(pages, "_identity_names", lambda: {})

    def account(profile_id, *, uid=None, phone=False, cookies=None, version=24, hold=False):
        folder = profiles / profile_id
        folder.mkdir()
        acct = {"facebook_uid": uid} if uid else {}
        if hold:
            acct["on_hold"] = {"since": "2026-12-01T00:00:00+00:00", "note": "x"}
        runtime = {"kind": "android_user", "device_serial": "P", "android_user_id": 3} if phone else {"kind": "docker"}
        (folder / "config.json").write_text(json.dumps({"id": profile_id, "name": profile_id.title(),
                                                       "runtime": runtime, "account": acct}))
        if cookies is not None:
            store = folder / "chrome_data" / "Default"
            store.mkdir(parents=True)
            db = sqlite3.connect(store / "Cookies")
            db.execute("CREATE TABLE meta (key TEXT, value TEXT)")
            db.execute("INSERT INTO meta VALUES ('version', ?)", (str(version),))
            db.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB)")
            for name, value in cookies.items():
                host = ".facebook.com"
                db.execute("INSERT INTO cookies VALUES (?, ?, '', ?)", (host, name, encrypt(host, value, version)))
            db.execute("INSERT INTO cookies VALUES ('.facebook.com', 'xs', '', ?)", (encrypt(".facebook.com", "secret"),))
            db.commit()
            db.close()
    return {"account": account, "profiles": profiles}


def config(env, profile_id):
    return json.loads((env["profiles"] / profile_id / "config.json").read_text())["account"]


def test_reads_the_uid_and_the_page_it_acts_as(env):
    env["account"]("acc_ann", cookies={"c_user": UID, "i_user": PAGE})
    assert browser_identity.read("acc_ann") == {"uid": UID, "page_id": PAGE}


def test_older_cookie_stores_without_the_host_hash_are_read_too(env):
    env["account"]("acc_ann", cookies={"c_user": UID}, version=23)
    assert browser_identity.read("acc_ann") == {"uid": UID, "page_id": None}


def test_a_value_that_does_not_check_out_gives_nothing():
    assert browser_identity.decrypt(".facebook.com", encrypt(".other.com", UID), 24) is None
    assert browser_identity.decrypt(".facebook.com", b"v11" + b"x" * 32, 24) is None
    assert browser_identity.decrypt(".facebook.com", b"v10" + b"x" * 5, 24) is None


def test_no_cookie_store_or_a_broken_one_is_no_reading(env):
    env["account"]("acc_ann")
    assert browser_identity.read("acc_ann") is None
    env["account"]("acc_bob", cookies={})
    (env["profiles"] / "acc_bob" / "chrome_data" / "Default" / "Cookies").write_bytes(b"not a database")
    assert browser_identity.read("acc_bob") is None
    assert browser_identity.read("../etc") is None


def test_a_new_uid_is_recorded_and_the_account_linked_to_its_page(env):
    env["account"]("acc_ann", cookies={"c_user": UID, "i_user": PAGE})
    result = browser_identity.refresh("acc_ann")
    assert (result["uid_change"], result["page"]) == ("recorded", "linked")
    assert config(env, "acc_ann")["facebook_uid"] == UID
    assert config(env, "acc_ann")["page_id"] == PAGE
    assert library.get_page(PAGE)["name"] == f"Page {PAGE}"
    assert [row["uid"] for row in library.pages()[0]["admin_rows"]] == [UID]


def test_an_identity_another_account_already_is_puts_this_one_on_hold(env):
    env["account"]("acc_ann", uid=UID)
    env["account"]("acc_bob", cookies={"c_user": UID, "i_user": PAGE})
    assert browser_identity.refresh("acc_bob")["uid_change"] == "held_duplicate"
    bob = config(env, "acc_bob")
    assert "facebook_uid" not in bob and bob["on_hold"]["note"].startswith("Its Facebook identity is already")
    assert library.pages() == []  # a held account links to no Page


def test_a_changed_identity_puts_the_account_on_hold_and_keeps_its_uid(env):
    env["account"]("acc_ann", uid=OTHER_UID, cookies={"c_user": UID})
    assert browser_identity.refresh("acc_ann")["uid_change"] == "held_mismatch"
    ann = config(env, "acc_ann")
    assert ann["facebook_uid"] == OTHER_UID and ann["on_hold"]["note"] == "Identity in the browser changed"


def test_a_logged_out_browser_and_a_phone_account_change_nothing(env):
    env["account"]("acc_ann", cookies={})
    env["account"]("acc_bob", phone=True, cookies={"c_user": UID})
    assert browser_identity.refresh("acc_ann") == {"uid": None, "page_id": None, "uid_change": None, "page": None}
    assert browser_identity.refresh("acc_bob") is None
    assert "facebook_uid" not in config(env, "acc_bob")


def test_reading_every_pc_account_at_once(env):
    env["account"]("acc_ann", cookies={"c_user": UID, "i_user": PAGE})
    env["account"]("acc_bob", uid=OTHER_UID, cookies={"c_user": UID})
    env["account"]("acc_cara")
    env["account"]("acc_dan", phone=True)
    summary = pages.read_pc_identities()
    assert (summary["read"], summary["unreadable"], summary["uids_recorded"], summary["linked"]) == (2, 1, 1, 1)
    assert summary["held"] == [{"profile_id": "acc_bob", "name": "Acc_Bob", "reason": "held_mismatch"}]


def test_a_warming_result_reads_the_identity_before_the_page_reading(env):
    env["account"]("acc_ann", cookies={"c_user": UID, "i_user": PAGE})
    facebook_page.record_from_result("acc_ann", {"account_snapshot": {"kind": "page", "name": "Daily News", "followers": 9}})
    assert config(env, "acc_ann")["page_id"] == PAGE
    page = library.get_page(PAGE)
    assert (page["name"], page["followers"]) == ("Daily News", 9)
