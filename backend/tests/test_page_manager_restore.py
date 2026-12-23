"""Page Manager phase 4: bring an admin back from a backup into a free Android user."""
import json
from types import SimpleNamespace

import pytest

from backend.core.jobs import maintenance_jobs
from backend.modules.page_manager import library, pages, restore
from backend.modules.page_manager.library import PageError
from backend.services import android_devices, facebook_page

PAGE, ANN, BOB, OTHER = "100000000000001", "61500000001", "61500000002", "61500000009"


class Refused(Exception):
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "page_manager")
    monkeypatch.setattr(android_devices, "PROFILES_DIR", profiles)
    monkeypatch.setattr(facebook_page, "PROFILES_DIR", profiles)
    monkeypatch.setattr(pages, "_health", lambda: {})
    monkeypatch.setattr(pages, "_backups", lambda: {ANN: {"count": 1, "latest": 1.0, "sources": ["phone_manager"]}})
    monkeypatch.setattr(pages, "_identity_names", lambda: {})
    store = {"devices": {"PHONE1": {"label": "Pixel 7", "last_scan": {"users": [
        {"user_id": 0, "user_serial": 0, "name": "Owner"},
        {"user_id": 10, "user_serial": 110, "name": "Spare"},
        {"user_id": 11, "user_serial": 111, "name": "Taken"},
        {"user_id": 12, "user_serial": None, "name": "Unverified"}]}}}}
    monkeypatch.setattr(android_devices, "load_store", lambda: store)
    state = {"links": {("PHONE1", 11, 111): {"profile_id": "acc_bob", "name": "Bob"}}, "holds": {}, "jobs": {},
             "started": [], "backups": {("phone_manager", "b1"): {"account_uid": ANN},
                                        ("phone_manager", "b2"): {"account_uid": OTHER}}}

    def start_restore(phone, user_id, source, backup_id, *, replace_account=False, expected_user_serial=None):
        state["started"].append((phone, user_id, source, backup_id, replace_account, expected_user_serial))
        job_id = f"job{len(state['started'])}"
        state["jobs"][job_id] = {"id": job_id, "state": maintenance_jobs.RUNNING}
        return state["jobs"][job_id]

    def resolve_source(source, backup_id):
        if (source, backup_id) not in state["backups"]:
            raise Refused("That backup is not in Phone Manager's library.")
        return state["backups"][(source, backup_id)]

    def account_uid(profile_id):
        config = json.loads((profiles / profile_id / "config.json").read_text())
        return (config.get("account") or {}).get("facebook_uid")

    jobs = SimpleNamespace(AdmissionRefused=Refused, start_restore=start_restore, resolve_source=resolve_source,
                           linked_account=lambda phone, user_id, serial, links=None: state["links"].get((phone, user_id, serial)))
    identities = SimpleNamespace(uid_on_user=lambda phone, user_id, serial: state["holds"].get((phone, user_id, serial)),
                                 account_uid=account_uid)
    monkeypatch.setattr(restore, "_phone_manager", lambda: (jobs, identities))
    monkeypatch.setattr(maintenance_jobs, "get", lambda job_id: state["jobs"].get(job_id))
    # No background settling in tests: it would outlive the test's folders.
    monkeypatch.setattr(restore, "watch", lambda: state.setdefault("watched", True))

    def import_user(phone, user_id, name, group="", proxy_id=None, require_proxy=False):
        state["require_proxy"] = require_proxy
        if state.get("no_proxy_room"):
            raise android_devices.PhoneProxyUnavailable("No eligible phone proxy has room.")
        profile_id = f"acc_new{user_id}"
        folder = profiles / profile_id
        folder.mkdir()
        account = {"facebook_uid": state["holds"].get((phone, user_id, 110 if user_id == 10 else None))}
        config = {"id": profile_id, "name": name, "runtime": {"kind": "android_user", "device_serial": phone,
                                                               "android_user_id": user_id}, "account": account}
        (folder / "config.json").write_text(json.dumps(config))
        state["links"][(phone, user_id, 110)] = {"profile_id": profile_id, "name": name}
        return config
    monkeypatch.setattr(android_devices, "import_user", import_user)

    library.create_page(PAGE, "Daily News")
    library.add_admin(PAGE, ANN)
    return state


def admin(uid=ANN):
    page = next(page for page in pages.overview()["pages"] if page["page_id"] == PAGE)
    return next(entry for entry in page["admins"] if entry["uid"] == uid)


def finish(env, job_id="job1", state=maintenance_jobs.SUCCEEDED, uid=ANN, error=None):
    env["jobs"][job_id] = {"id": job_id, "state": state, "error": error, "result": {"identity": {"uid": uid}}}
    if state == maintenance_jobs.SUCCEEDED and uid:
        env["holds"][("PHONE1", 10, 110)] = uid


def start(**changes):
    values = {"source": "phone_manager", "backup_id": "b1", "phone": "PHONE1", "user_id": 10, "user_serial": 110,
              "account_name": "Ann (restored)", **changes}
    return restore.start(PAGE, ANN, **values)


def test_every_verified_user_but_the_owner_is_offered_with_its_account(env):
    users = restore.options(PAGE, ANN)["users"]
    assert [(user["user_id"], user["user_name"], user["account"]) for user in users] == [
        (10, "Spare", None), (11, "Taken", {"profile_id": "acc_bob", "name": "Bob"})]


def test_a_user_with_an_account_is_restored_into_only_once_the_person_confirms(env):
    with pytest.raises(PageError, match="Confirm"):
        start(user_id=11, user_serial=111)
    assert env["started"] == []
    start(user_id=11, user_serial=111, replace_account=True)
    assert env["started"] == [("PHONE1", 11, "phone_manager", "b1", True, 111)]


def test_a_restore_runs_phone_managers_job_without_replacing_any_account(env):
    job = start()
    assert env["started"] == [("PHONE1", 10, "phone_manager", "b1", False, 110)]
    assert env["watched"]
    assert admin()["restore"]["state"] == "running" and admin()["restore"]["job_id"] == job["id"]
    with pytest.raises(PageError, match="already running"):
        start()


def test_a_restore_is_refused_for_the_wrong_backup_a_taken_user_or_no_name(env):
    with pytest.raises(PageError, match="not this admin's identity"):
        start(backup_id="b2")
    with pytest.raises(PageError, match="Confirm"):
        start(user_id=11, user_serial=111)
    with pytest.raises(PageError, match="can't be used"):
        start(user_serial=999)
    with pytest.raises(PageError, match="name"):
        start(account_name="  ")
    with pytest.raises(PageError, match="not in Phone Manager"):
        start(backup_id="missing")
    assert env["started"] == []


def test_an_admin_that_already_is_an_account_is_not_restored(env, tmp_path):
    folder = android_devices.PROFILES_DIR / "acc_ann"
    folder.mkdir()
    (folder / "config.json").write_text(json.dumps({"id": "acc_ann", "name": "Ann", "runtime": {"kind": "docker"},
                                                    "account": {"facebook_uid": ANN}}))
    with pytest.raises(PageError, match="already the account"):
        restore.options(PAGE, ANN)


def test_a_successful_restore_creates_the_account_and_links_it_to_the_page(env):
    start()
    assert admin()["state"] == "backup_only"
    finish(env)
    entry = admin()
    assert entry["restore"]["state"] == "linked" and entry["restore"]["profile_id"] == "acc_new10"
    assert entry["state"] == "live" and entry["account"]["profile_id"] == "acc_new10"
    config = json.loads((android_devices.PROFILES_DIR / "acc_new10" / "config.json").read_text())
    assert config["name"] == "Ann (restored)" and config["account"]["page_id"] == PAGE
    assert env["require_proxy"] is True  # a restored admin gets a pool proxy, never the phone's own internet


def test_a_restore_with_no_proxy_room_creates_no_account_and_says_why(env):
    env["no_proxy_room"] = True
    start()
    finish(env)
    record = admin()["restore"]
    assert record["state"] == "needs_attention" and "No eligible phone proxy" in record["message"]
    assert not (android_devices.PROFILES_DIR / "acc_new10").exists()


def test_a_failed_restore_creates_nothing_and_says_why(env):
    start()
    finish(env, state=maintenance_jobs.FAILED, error="Facebook is not installed for this user.")
    record = admin()["restore"]
    assert (record["state"], record["message"]) == ("failed", "Facebook is not installed for this user.")
    assert not (android_devices.PROFILES_DIR / "acc_new10").exists()


def test_another_identity_on_the_user_after_the_restore_creates_no_account(env):
    start()
    finish(env, uid=OTHER)
    record = admin()["restore"]
    assert record["state"] == "needs_attention" and OTHER in record["message"]
    assert not (android_devices.PROFILES_DIR / "acc_new10").exists()


def test_settling_is_done_once(env):
    start()
    finish(env)
    assert len(restore.settle()) == 1
    assert restore.settle() == []


def test_a_user_holding_another_accounts_identity_is_offered_naming_that_account(env):
    folder = android_devices.PROFILES_DIR / "acc_other"
    folder.mkdir()
    (folder / "config.json").write_text(json.dumps({"id": "acc_other", "name": "Other", "runtime": {"kind": "docker"},
                                                    "account": {"facebook_uid": OTHER}}))
    env["holds"][("PHONE1", 10, 110)] = OTHER
    users = {user["user_id"]: user for user in restore.options(PAGE, ANN)["users"]}
    assert sorted(users) == [10, 11]
    assert users[10]["holds_owner"] == {"profile_id": "acc_other", "name": "Other"}
    assert users[11]["holds_owner"] is None
