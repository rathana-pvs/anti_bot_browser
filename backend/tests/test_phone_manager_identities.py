"""Facebook identities: reading who is logged in on a user or in a backup, recording what the phone
showed, and the account rules (one identity per account; a changed identity holds the account)."""
import base64
import json
import shlex

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.core.jobs import maintenance_jobs
from backend.modules.phone_manager import identities, jobs, library
from backend.modules.phone_manager.operations import read_identity as read_op
from backend.services import account_hold, android_devices
from backend.tests.test_phone_manager_capture import USB, as_the_phone_parses, fake_worker, no_progress, wait_finished
from backend.tests.test_phone_manager_restore import (  # noqa: F401 (fixture)
    NEW, OLD, PACKAGE, RESTORED, FilesPhone, account_config, config_of, hybrid_archive, own_backup, phone,
    restore_worker,
)

# Facebook data with nobody logged in: the restore tests' previous data without its login file.
OLD = {name: data for name, data in OLD.items() if not name.endswith("authentication.xml")}

ANN, BOB = "61500000001", "61500000002"


def light_prefs(**values) -> bytes:
    """Facebook's binary light-prefs format: a header, then `\\x05 <key>` and `<value>` with 2-byte lengths."""
    data = b"\x01\x00\x00\x00"
    for key, value in values.items():
        encoded, raw = key.encode(), value.encode()
        data += b"\x05" + len(encoded).to_bytes(2, "big") + encoded + len(raw).to_bytes(2, "big") + raw
    return data


def logged_in(uid: str, name: str) -> dict[str, bytes]:
    """The files that say who is logged in: shared-prefs XML here, light prefs in `logged_in_light`."""
    return {
        "shared_prefs/authentication.xml": f'<map><string name="uid">{uid}</string><string name="access_token">SECRET</string></map>'.encode(),
        f"shared_prefs/logged_in_{uid}.xml": f'<map><string name="name">{name}</string></map>'.encode(),
    }


# --- reading the preference formats ------------------------------------------------------------------

def test_preferences_are_read_from_each_format_and_only_the_named_field():
    assert identities.preference(b'<map><string name="uid">123456</string></map>', "uid") == "123456"
    assert identities.preference(b'<map><long name="uid" value="123456" /></map>', "uid") == "123456"
    assert identities.preference(light_prefs(uid="123456", access_token="SECRET"), "uid") == "123456"
    assert identities.preference(b'{"uid": 123456}', "uid") == "123456"
    assert identities.preference(b'{"uid": true}', "uid") is None
    assert identities.preference(b"<map><bad", "uid") is None
    # Two different values is ambiguous, not a guess.
    assert identities.preference(light_prefs(uid="1") + b"\x05\x00\x03uid\x00\x012", "uid") is None


def test_the_identity_in_a_backup_is_read_offline(tmp_path):
    archive = tmp_path / "b.tar.gz"
    archive.write_bytes(hybrid_archive({**NEW, **logged_in(ANN, "Ann Lee")}))
    assert identities.identity_in_archive(archive) == {"uid": ANN, "name": "Ann Lee"}
    archive.write_bytes(hybrid_archive({
        **NEW, f"app_light_prefs/{PACKAGE}/authentication": light_prefs(uid=BOB),
        f"app_light_prefs/{PACKAGE}/logged_in_{BOB}": light_prefs(first_name="Bob", last_name="Ray")}))
    assert identities.identity_in_archive(archive) == {"uid": BOB, "name": "Bob Ray"}
    archive.write_bytes(hybrid_archive(NEW))
    assert identities.identity_in_archive(archive) == {"uid": None, "name": None}
    archive.write_bytes(b"not an archive")
    assert identities.identity_in_archive(archive) == {"uid": None, "name": None}


def test_disagreeing_files_are_not_trusted():
    files = {**logged_in(ANN, "Ann"), f"shared_prefs/logged_in_{ANN}.xml": f'<map><string name="uid">{BOB}</string></map>'.encode()}
    with pytest.raises(identities.IdentityUnreadable):
        identities.identity_from(lambda path: files.get(path, b""))


# --- the worker's read -------------------------------------------------------------------------------

class ReadablePhone(FilesPhone):
    """FilesPhone that answers the size check and base64 read of one file."""

    def shell(self, serial, *command, timeout=None):
        command = as_the_phone_parses(command)
        if command[0] == "sh" and "stat -c %s" in command[2]:  # only the script after -c runs
            path = shlex.split(command[2])[2]
            data = self.fs[self._user(path)].get(path.split(f"/{PACKAGE}/", 1)[1])
            return "" if data is None else str(len(data))
        if command[0] == "base64":
            path = command[1]
            assert self.root
            return base64.b64encode(self.fs[self._user(path)][path.split(f"/{PACKAGE}/", 1)[1]]).decode()
        if command[0] == "am" and command[1] == "force-stop":
            self.calls.append(("force-stop", int(command[3])))
            return ""
        return super().shell(serial, *command, timeout=timeout)


def test_reading_a_stopped_user_starts_it_with_facebook_closed_and_stops_it_again():
    phone = ReadablePhone(files={**OLD, **logged_in(ANN, "Ann Lee")})
    found = read_op.read_identity(phone, USB, 11, no_progress, expected_user_serial=111)
    assert found["uid"] == ANN and found["name"] == "Ann Lee" and found["user_serial"] == 111
    assert ("start", 11) in phone.calls and ("force-stop", 11) in phone.calls and ("stop", 11) in phone.calls
    # Back as it was: the same users running, ADB not root, nothing written.
    assert phone.running == {10, 12} and not phone.root and phone.fs[11] == {**OLD, **logged_in(ANN, "Ann Lee")}
    assert "SECRET" not in json.dumps(found)


def test_a_running_user_is_read_and_left_running():
    phone = ReadablePhone(files=logged_in(ANN, "Ann"))
    phone.running.add(11)
    assert read_op.read_identity(phone, USB, 11, no_progress)["uid"] == ANN
    assert phone.running == {10, 11, 12} and ("stop", 11) not in phone.calls


def test_a_user_without_a_login_or_facebook_reads_as_nobody():
    assert read_op.read_identity(ReadablePhone(files=OLD), USB, 11, no_progress)["uid"] is None
    phone = ReadablePhone()
    phone.installed = {10}
    found = read_op.read_identity(phone, USB, 11, no_progress)
    assert found["facebook_installed"] is False and not any(call[0] == "root" for call in phone.calls)
    with pytest.raises(read_op.ReadFailed, match="created again"):
        read_op.read_identity(ReadablePhone(), USB, 11, no_progress, expected_user_serial=999)


# --- the job and the account rules -------------------------------------------------------------------

def read_worker(uid, name="Ann", user_id=11):
    return f"""
import json, sys
from pathlib import Path
(Path(sys.argv[1]) / "result.json").write_text(json.dumps({{"status": "succeeded", "identity": {{
    "user_id": {user_id}, "user_serial": 100 + {user_id}, "uid": {uid!r}, "name": {name!r},
    "facebook_installed": True, "warnings": []}}}}))
"""


def add_account(tmp_path, profile_id, user_id, name, uid=None, *, runtime=None):
    folder = tmp_path / "profiles" / profile_id
    folder.mkdir(parents=True, exist_ok=True)
    config = account_config(profile_id, user_id or 0, name)
    if runtime is not None:
        config["runtime"] = runtime
    if uid:
        config["account"] = {"facebook_uid": uid}
    (folder / "config.json").write_text(json.dumps(config))


def test_a_read_records_the_identity_and_fills_in_the_accounts_uid(phone, tmp_path, monkeypatch):
    add_account(tmp_path, "acct11", 11, "Alice")  # identity not known yet
    monkeypatch.setattr(jobs, "_spawn", fake_worker(read_worker(ANN, "Ann Lee")))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["state"] == "succeeded" and done["result"]["identity"] == {"uid": ANN, "name": "Ann Lee"}
    assert done["result"]["account_change"]["change"] == "recorded"
    assert identities.account_uid("acct11") == ANN and account_hold.on_hold(config_of(tmp_path, "acct11")) is None
    assert library.current_holders(USB)[0] | {"uid": ANN, "user_id": 11, "user_serial": 111, "how": "read"} == library.current_holders(USB)[0]
    assert [row["uid"] for row in library.identities()] == [ANN]
    assert android_devices.job_on(USB) is None

    # Read again with the same identity: nothing changes.
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["result"]["account_change"] is None


def test_a_read_names_an_account_that_has_only_a_stand_in_name(phone, tmp_path, monkeypatch):
    add_account(tmp_path, "acct11", 11, "u11")
    config = config_of(tmp_path, "acct11")
    config["account"] = {android_devices.NAME_FROM_FACEBOOK: True}
    (tmp_path / "profiles" / "acct11" / "config.json").write_text(json.dumps(config))
    monkeypatch.setattr(jobs, "_spawn", fake_worker(read_worker(ANN, "Ann Lee")))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["result"]["account_change"] | {"change": "recorded", "name": "Ann Lee", "was": "u11"} == done["result"]["account_change"]
    config = config_of(tmp_path, "acct11")
    assert config["name"] == "Ann Lee" and android_devices.NAME_FROM_FACEBOOK not in config["account"]
    # The phone takes the new name the next time the account opens.
    assert config.get("android_details_pending") is True


def test_reading_a_recreated_user_does_not_change_the_previous_accounts_identity(phone, tmp_path, monkeypatch):
    previous = account_config("acct11", 11, "Alice")["runtime"]
    add_account(tmp_path, "acct11", 11, "Alice", BOB, runtime={**previous, "android_user_serial": 77})
    before = config_of(tmp_path, "acct11")
    monkeypatch.setattr(jobs, "_spawn", fake_worker(read_worker(ANN)))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["state"] == "succeeded" and done["result"]["account_change"] is None
    assert config_of(tmp_path, "acct11") == before
    assert identities.uid_on_user(USB, 11, 111) == ANN


def test_another_identity_on_the_phone_holds_the_account(phone, tmp_path, monkeypatch):
    add_account(tmp_path, "acct11", 11, "Alice", ANN)
    monkeypatch.setattr(jobs, "_spawn", fake_worker(read_worker(BOB, "Bob")))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["result"]["account_change"] == {"profile_id": "acct11", "name": "Alice", "change": "held_mismatch", "found": BOB}
    config = config_of(tmp_path, "acct11")
    assert config["account"]["facebook_uid"] == ANN  # an account is one identity: never rewritten
    assert "Identity on the phone changed" in json.dumps(account_hold.on_hold(config))


def test_an_identity_that_already_is_another_account_holds_this_one(phone, tmp_path, monkeypatch):
    add_account(tmp_path, "acct11", 11, "Alice")  # identity not known yet
    add_account(tmp_path, "pc-ann", None, "Ann on the PC", ANN, runtime={"kind": "browser"})
    monkeypatch.setattr(jobs, "_spawn", fake_worker(read_worker(ANN)))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    change = done["result"]["account_change"]
    assert change["change"] == "held_duplicate" and change["other"]["name"] == "Ann on the PC"
    assert identities.account_uid("acct11") is None and account_hold.on_hold(config_of(tmp_path, "acct11"))


def test_a_detached_account_does_not_own_its_identity(phone, tmp_path, monkeypatch):
    add_account(tmp_path, "acct11", 11, "Alice")  # identity not known yet
    add_account(tmp_path, "old", None, "Old", ANN, runtime={**account_config("old", 0, "Old")["runtime"],
                                                            "android_user_id": None, "detached": {"android_user_id": 11}})
    monkeypatch.setattr(jobs, "_spawn", fake_worker(read_worker(ANN)))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["result"]["account_change"]["change"] == "recorded"


def test_a_read_that_dies_keeps_the_phone_held(phone, monkeypatch):
    monkeypatch.setattr(jobs, "_spawn", fake_worker("import os; os._exit(9)"))
    done = wait_finished(jobs.start_read(USB, 11, client=phone)["id"])
    assert done["state"] == "interrupted" and android_devices.job_on(USB)
    assert library.current_holders(USB) == []


def test_importing_a_user_whose_identity_is_already_an_account_is_refused(phone, tmp_path, monkeypatch):
    add_account(tmp_path, "pc-ann", None, "Ann on the PC", ANN, runtime={"kind": "browser"})
    library.observe(USB, 10, 110, ANN, "Ann", library.READ, "j1")
    from backend.modules.phone_manager import module  # noqa: F401 — installs the identity source
    with pytest.raises(ValueError, match="Ann on the PC"):
        android_devices.import_user(USB, 10, name="Ann again")
    # A user recreated since (another serial) is a different user: its old identity doesn't count.
    assert identities.uid_on_user(USB, 10, 999) is None and identities.uid_on_user(USB, 10, 110) == ANN


def test_the_account_form_cannot_change_the_identity():
    assert "facebook_uid" in account_hold.SERVER_KEYS


# --- backups and restores ----------------------------------------------------------------------------

def test_a_restore_is_the_same_identity_only_when_both_uids_match(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, {**NEW, **logged_in(ANN, "Ann")}, profile_id="acct11", profile_name="Alice")
    # The account's identity isn't known yet: treated as another identity, so confirmation is needed.
    assert not jobs.restore_preview(USB, 11, "phone_manager", backup["id"])["same_identity"]
    add_account(tmp_path, "acct11", 11, "Alice", ANN)
    preview = jobs.restore_preview(USB, 11, "phone_manager", backup["id"])
    assert preview["same_identity"] and not preview["detaches_account"]
    # The backup's identity was read once and kept.
    assert library.get(backup["id"])["identity_uid"] == ANN

    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED, snapshot=hybrid_archive({**OLD, **logged_in(BOB, "Bob")}))))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "succeeded" and done["result"]["identity"]["uid"] == ANN
    assert done["result"]["account_change"] is None and account_hold.on_hold(config_of(tmp_path, "acct11")) is None
    held = library.current_holders(USB)[0]
    assert held["uid"] == ANN and held["how"] == library.RESTORED
    # The "Before restore" backup knows whose data it holds.
    before = next(item for item in library.listing() if item["kind"] == library.KIND_BEFORE_RESTORE)
    assert library.get(before["id"])["identity_uid"] == BOB


def test_identity_listing_hides_credentials_and_the_reveal_route_shows_them(phone, tmp_path, monkeypatch):
    library.upsert_identity(ANN, "Ann", "import", password="hunter2", secret="JBSWY3DP")
    add_account(tmp_path, "acct11", 11, "Alice", ANN)
    app = FastAPI()
    module_registry.include_modules(app)
    with TestClient(app) as client:
        listing = client.get("/api/phone-manager/identities/library").json()
        [row] = [row for row in listing["identities"] if row["uid"] == ANN]
        assert row["has_password"] and row["has_2fa"] and row["in_use"]["account"]["name"] == "Alice"
        assert "hunter2" not in json.dumps(listing) and "JBSWY3DP" not in json.dumps(listing)
        revealed = client.get(f"/api/phone-manager/identities/{ANN}/credentials").json()
        assert revealed["password"] == "hunter2" and revealed["secret"] == "JBSWY3DP"
        assert client.get("/api/phone-manager/identities/1/credentials").status_code == 404
    assert maintenance_jobs.jobs() == []
