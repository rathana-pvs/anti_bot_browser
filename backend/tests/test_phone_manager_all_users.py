"""Phone Manager: Back up all and Clean all users, and the rules for which users each touches."""
import shutil
import threading
from types import SimpleNamespace

import pytest

from backend.core.jobs import maintenance_jobs
from backend.modules.phone_manager import hybrid_library, jobs, library, phone_users, read_all, restore_many
from backend.services import android_clean, android_devices
from backend.tests.test_android_clean import APPS, FakePhone, account  # noqa: F401 (fixture)

ANN, BOB, CAT = "61500000001", "61500000002", "61500000003"


def user(user_id, identity=None, account=None, serial=None, seen=True):
    return {"user_id": user_id, "name": f"U{user_id}", "user_serial": 100 + user_id if serial is None else serial,
            "seen_in_last_scan": seen, "identity": identity, "account": account}


def seen(uid, source="pm_read", name=None):
    return {"uid": uid, "name": name, "source": source}


@pytest.fixture
def phone_with_users(monkeypatch):
    users = [
        user(0),                                                        # the owner: never touched
        user(10, seen(ANN, name="Ann")),                                # backed up
        user(11, seen(BOB)),                                            # no backup
        user(12, seen(None)),                                           # read: no login
        user(13, seen(None, "pm_cleaned")),                             # cleaned
        user(14),                                                       # nothing known
        user(15, seen(None, "restore-failed")),                         # unknown after a failed restore
        user(16, seen(ANN), {"profile_id": "p16", "name": "Mix", "facebook_uid": CAT, "mismatch": True}),
        user(17, None, {"profile_id": "p17", "name": "Acc", "facebook_uid": ANN, "mismatch": False}),
        user(18, seen(ANN), serial=None) | {"user_serial": None},       # not verified
        user(19, seen(ANN), seen=False),                                # not in the last scan
        user(20, seen(None, "pm_cleaned"), {"profile_id": "p20", "name": "Kept", "facebook_uid": BOB, "mismatch": False}),
    ]
    monkeypatch.setattr(phone_users, "listing", lambda serial: {
        "serial": "PHONE1", "scanned_at": 1, "library_available": True, "users": [dict(row) for row in users]})
    backups = {ANN}
    monkeypatch.setattr(library, "uids_with_backups", lambda uids: uids & backups)
    monkeypatch.setattr(hybrid_library, "uids_with_backups", lambda uids: set())
    return SimpleNamespace(users=users, backups=backups)


def actions(plan):
    return {row["user_id"]: (row["action"], row["reason"]) for row in plan["users"]}


def test_clean_needs_nothing_to_lose(phone_with_users):
    assert actions(phone_users.plan("PHONE1", "clean")) == {
        10: ("clean", None),
        11: ("skip", "No backup: back it up first"),
        12: ("clean", "No Facebook account"),
        13: ("clean", "No Facebook account"),
        14: ("skip", "Not read yet: read it first"),
        15: ("skip", "Not read yet: read it first"),
        16: ("skip", "No backup: back it up first"),  # its account's identity has none
        17: ("clean", None),
        18: ("skip", "Not verified: scan the phone again"),
        20: ("clean", "No Facebook account"),  # cleaned before, its account kept: the phone is empty
    }


def test_a_backup_in_hybrids_library_counts(phone_with_users, monkeypatch):
    monkeypatch.setattr(hybrid_library, "uids_with_backups", lambda uids: uids & {BOB})
    assert actions(phone_users.plan("PHONE1", "clean"))[11] == ("clean", None)

    def unavailable(uids):
        raise hybrid_library.LibraryUnavailable("gone")
    monkeypatch.setattr(hybrid_library, "uids_with_backups", unavailable)
    assert actions(phone_users.plan("PHONE1", "clean"))[11][0] == "skip"


def test_backup_all_skips_users_with_no_login_and_by_default_those_backed_up(phone_with_users):
    assert actions(phone_users.plan("PHONE1", "backup")) == {
        10: ("skip", "Already backed up"), 11: ("backup", None), 12: ("skip", "No Facebook account"),
        13: ("skip", "No Facebook account"), 14: ("backup", None), 15: ("backup", None), 16: ("backup", None),
        17: ("skip", "Already backed up"), 18: ("skip", "Not verified: scan the phone again"),
        20: ("skip", "No Facebook account")}
    everyone = actions(phone_users.plan("PHONE1", "backup", only_missing=False))
    assert everyone[10] == everyone[17] == ("backup", None)


def test_backups_of_any_age_are_found_by_identity(tmp_path):
    library.reset_for_tests(tmp_path / "pm")
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(b"data")
    library.register("job1", archive, {"phone": "PHONE1", "user_id": 10}, identity_uid=ANN)
    assert library.uids_with_backups({ANN, BOB}) == {ANN}
    assert library.uids_with_backups(set()) == set()


# --- the runs ---------------------------------------------------------------------------------------

@pytest.fixture
def runs(monkeypatch, phone_with_users):
    monkeypatch.setattr(read_all, "POLL_SECONDS", 0)
    monkeypatch.setattr(read_all, "_runs", {})
    monkeypatch.setattr(restore_many, "_runs", {})
    monkeypatch.setattr(android_devices, "canonical_serial", lambda serial: serial)
    state = {"captured": [], "cleaned": [], "busy": 0}

    def start_capture(phone, user_id):
        state["captured"].append(user_id)
        return {"id": f"job{user_id}"}
    monkeypatch.setattr(jobs, "start_capture", start_capture)
    monkeypatch.setattr(maintenance_jobs, "get", lambda job_id: {"id": job_id, "state": maintenance_jobs.SUCCEEDED})

    def clean_user(phone, user_id, user_serial):
        if state["busy"]:
            state["busy"] -= 1
            raise android_devices.PhoneRooted(android_devices.ROOT_MESSAGE)
        state["cleaned"].append((user_id, user_serial))
        return {}
    monkeypatch.setattr(android_clean, "clean_user", clean_user)
    return state


def finish(serial="PHONE1"):
    for _ in range(500):
        current = read_all.status(serial)
        if not current["running"]:
            return current
        threading.Event().wait(0.01)
    raise AssertionError("the run did not finish")


def test_backup_all_backs_up_the_planned_users_in_turn(runs):
    status = read_all.start_backup("PHONE1")
    assert status["operation"] == "backup" and status["queue"] == [11, 14, 15, 16]
    result = finish()
    assert runs["captured"] == [11, 14, 15, 16] and result["failed"] == []
    assert {row["user_id"] for row in result["skipped"]} == {10, 12, 13, 17, 18, 20}


def test_backing_up_chosen_users_backs_up_each_even_when_already_backed_up(runs):
    status = read_all.start_backup("PHONE1", user_ids=[10, 12, 14])
    assert status["queue"] == [10, 14]
    result = finish()
    assert runs["captured"] == [10, 14]
    assert [(row["user_id"], row["reason"]) for row in result["skipped"]] == [(12, "No Facebook account")]
    with pytest.raises(jobs.AdmissionRefused, match="user 13: No Facebook account"):
        read_all.start_backup("PHONE1", user_ids=[13])


def test_clean_all_cleans_only_confirmed_users_the_plan_allows_waiting_while_adb_is_root(runs):
    runs["busy"] = 1
    status = read_all.start_clean("PHONE1", [10, 11, 12, 17])
    assert status["operation"] == "clean" and status["queue"] == [10, 12, 17]
    result = finish()
    assert runs["cleaned"] == [(10, 110), (12, 112), (17, 117)]
    assert [(row["user_id"], row["reason"]) for row in result["skipped"]] == [(11, "No backup: back it up first")]


def test_a_user_that_changed_after_confirming_is_left_alone(runs, phone_with_users, monkeypatch):
    real_clean = android_clean.clean_user

    def clean_then_lose_backup(phone, user_id, user_serial):
        phone_with_users.backups.discard(ANN)  # e.g. its backups were deleted meanwhile
        return real_clean(phone, user_id, user_serial)
    monkeypatch.setattr(android_clean, "clean_user", clean_then_lose_backup)
    read_all.start_clean("PHONE1", [10, 17])
    result = finish()
    assert runs["cleaned"] == [(10, 110)]
    assert [(row["user_id"], row["reason"]) for row in result["skipped"]] == [(17, "No backup: back it up first")]
    assert result["failed"] == []


def test_clean_all_refuses_the_owner_and_users_it_may_not_clean(runs):
    with pytest.raises(jobs.AdmissionRefused, match="owner"):
        read_all.start_clean("PHONE1", [0, 10])
    with pytest.raises(jobs.AdmissionRefused, match="user 11: No backup"):
        read_all.start_clean("PHONE1", [11])


def test_one_run_per_phone_and_restores_wait_for_it(runs, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(read_all, "_clean_one", lambda phone, user: gate.wait(5) and None)
    read_all.start_clean("PHONE1", [10])
    with pytest.raises(jobs.PhoneBusy, match="cleaned"):
        read_all.start_backup("PHONE1")
    with pytest.raises(jobs.PhoneBusy, match="backed up or cleaned"):
        monkeypatch.setattr(restore_many, "_refuse_duplicates", lambda *args: None)
        restore_many.start("PHONE1", [{"user_id": 12, "backup_id": "b", "user_serial": 112}])
    gate.set()
    finish()


# --- cleaning one user without going through an account ---------------------------------------------

def test_clean_user_wipes_a_user_with_no_account_here(account):  # noqa: F811
    phone = FakePhone()
    shutil.rmtree(account.root / "profile_020")  # no account lives on user 11
    result = android_clean.clean_user("PIXEL", 11, 13, client=phone)
    assert [event[1] for event in phone.events if event[0] == "clear"] == APPS
    assert result["account"] is None and account.released == []
    [held] = library.current_holders("PIXEL")
    assert (held["user_id"], held["uid"], held["how"]) == (11, None, "cleaned")


def test_clean_user_deletes_the_account_that_lives_on_it(account):  # noqa: F811
    result = android_clean.clean_user("PIXEL", 11, 13, client=FakePhone())
    assert result["account"]["profile_id"] == "profile_020"
    assert not (account.root / "profile_020").exists() and account.released == ["profile_020"]


def test_clean_user_never_touches_a_recreated_user_or_the_owner(account):  # noqa: F811
    phone = FakePhone(user_serial=99)
    with pytest.raises(ValueError, match="created again"):
        android_clean.clean_user("PIXEL", 11, 13, client=phone)
    assert phone.events == [] and (account.root / "profile_020").exists()
    with pytest.raises(ValueError, match="control user"):
        android_clean.clean_user("PIXEL", 0, 0, client=phone)


def test_a_failed_wipe_keeps_the_account(account):  # noqa: F811
    with pytest.raises(android_clean.StepFailed, match="did not clear Facebook"):
        android_clean.clean_user("PIXEL", 11, 13, client=FakePhone(fail={"com.facebook.katana"}))
    assert (account.root / "profile_020").exists() and account.released == []


def test_clean_user_frees_the_user_and_its_proxy_and_records_it_empty(account):  # noqa: F811
    phone = FakePhone()
    result = android_clean.clean_user("PIXEL", 11, 13, client=phone)
    assert [event[1] for event in phone.events if event[0] == "clear"] == APPS
    assert result["account"] == {"profile_id": "profile_020", "name": result["account"]["name"]}
    assert account.released == ["profile_020"] and not (account.root / "profile_020").exists()
    [held] = library.current_holders("PIXEL")
    assert (held["user_id"], held["uid"], held["how"]) == (11, None, "cleaned")
