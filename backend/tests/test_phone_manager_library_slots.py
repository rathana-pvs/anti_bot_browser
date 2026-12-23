"""The Library's identity rows: Original / Latest backups, hidden copies, Unidentified and folders
(docs/PHONE_LIBRARY_PLAN.md, step 1: schema and the move of existing data)."""
import sqlite3
from contextlib import closing

from backend.db.accounts_domain import ACCOUNTS
from backend.db.core import Database
from backend.db.cutover import cutover_settings
from backend.db.domain_cutover import import_domain
from backend.db.library_domains import PHONE, PHONE_LIBRARY, library_migrations
from backend.db.migrate import application_migrations, migrate
from backend.db.queue_domain import QUEUE
from backend.db.runtime import bind
from backend.modules.phone_manager import library

BACKUP = """INSERT INTO backups (id, sha256, filename, size, created, kind, identity_uid, folder_id)
            VALUES (?, ?, ?, 1, ?, ?, ?, ?)"""


def _old_library(path):
    """A library file as the previous build left it (schema version 7), with:
    UID 111: imported at t=1, backed up at t=5 (in folder A) and t=9 (in folder B), plus an older
             capture at t=0 — Original is the import, Latest the t=9 backup, the rest hidden.
    UID 222: one capture — both Original and Latest.
    UID 333: a backup names it but no identity row exists — the row is made.
    and one backup with no UID — Unidentified."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as raw:
        for number, script in enumerate(library.MIGRATIONS[:7], start=1):
            raw.executescript(script)
            raw.execute(f"PRAGMA user_version = {number}")
        raw.executemany("INSERT INTO identities (uid, name, created, updated, source) VALUES (?, ?, 0, 0, 'import')",
                        [("111", "One"), ("222", "Two")])
        raw.executemany("INSERT INTO backup_folders (id, name, created) VALUES (?, ?, 0)", [("fa", "A"), ("fb", "B")])
        raw.executemany(BACKUP, [
            ("old", "s0", "f0", 0.0, "backup", "111", None),
            ("imp", "s1", "f1", 1.0, "imported", "111", None),
            ("mid", "s2", "f2", 5.0, "backup", "111", "fa"),
            ("new", "s3", "f3", 9.0, "before_restore", "111", "fb"),
            ("two", "s4", "f4", 3.0, "backup", "222", None),
            ("orphan", "s5", "f5", 4.0, "backup", "333", None),
            ("loose", "s6", "f6", 2.0, "imported", None, "fa"),
        ])
        raw.commit()


def _check_sorted(rows, identities):
    assert {row["id"]: row["slot"] for row in rows} == {
        "old": "hidden", "imp": "original", "mid": "hidden", "new": "latest",
        "two": "latest", "orphan": "latest", "loose": "unidentified"}
    by_uid = {row["uid"]: row for row in identities}
    assert set(by_uid) == {"111", "222", "333"}
    assert (by_uid["111"]["original_backup_id"], by_uid["111"]["latest_backup_id"], by_uid["111"]["folder_id"]) == \
        ("imp", "new", "fb")
    assert (by_uid["222"]["original_backup_id"], by_uid["222"]["latest_backup_id"], by_uid["222"]["folder_id"]) == \
        ("two", "two", None)
    assert by_uid["333"]["source"] == "backup"
    assert all(row["attention_at"] is None and row["attention_note"] == "" for row in identities)


def test_an_old_library_file_is_sorted_into_original_latest_and_hidden_copies(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "phone")
    _old_library(tmp_path / "phone" / "library.sqlite3")
    _check_sorted(library.listing(), library.identities())
    assert library.slot_summary() == {"identities": 3, "with_latest": 3, "without_backup": 0, "latest": 3,
                                      "original": 1, "hidden": 2, "unidentified": 1, "split_folders": ["111"]}
    # Nothing was deleted: every archive record is still there.
    assert len(library.listing()) == 7


def test_deleting_a_backup_or_folder_clears_what_points_at_it(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "phone")
    _old_library(tmp_path / "phone" / "library.sqlite3")
    library.delete_backups(["new", "imp"])
    library.delete_folder("fb")
    one = next(row for row in library.identities() if row["uid"] == "111")
    assert (one["original_backup_id"], one["latest_backup_id"], one["folder_id"]) == (None, None, None)


def test_the_database_keeps_its_shipped_step_numbers():
    steps = library_migrations()["phone_library"]
    assert len(steps) == len(library.MIGRATIONS) + 1
    # Step 8 stays the database's devices step, so a database already at 8 runs only the new ones.
    assert any("device_aliases" in statement for statement in steps[library.STEPS_BEFORE_DEVICES])
    assert any("latest_backup_id" in statement for statement in steps[library.STEPS_BEFORE_DEVICES + 1])


def _database(root, migrations):
    (root / "data").mkdir(exist_ok=True)
    database = Database(root / "data" / "app.sqlite3")
    migrate(database, migrations)
    cutover_settings(database)
    for domain in (ACCOUNTS, QUEUE, PHONE_LIBRARY):
        import_domain(root, database, domain)
    return database


def test_a_database_from_the_previous_build_is_sorted_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_DIR", (tmp_path / PHONE).parent)
    migrations = application_migrations()
    previous = {**migrations, "phone_library": migrations["phone_library"][:library.STEPS_BEFORE_DEVICES + 1]}
    database = _database(tmp_path, previous)
    with database.transaction() as db:
        db.executemany("INSERT INTO identities (uid, name, created, updated, source) VALUES (?, ?, 0, 0, 'import')",
                       [("111", "One"), ("222", "Two"), ("333", None)])
        db.executemany("INSERT INTO backup_folders (id, name, created) VALUES (?, ?, 0)", [("fa", "A"), ("fb", "B")])
        db.executemany(BACKUP, [
            ("old", "s0", "f0", 0.0, "backup", "111", None), ("imp", "s1", "f1", 1.0, "imported", "111", None),
            ("mid", "s2", "f2", 5.0, "backup", "111", "fa"), ("new", "s3", "f3", 9.0, "before_restore", "111", "fb"),
            ("two", "s4", "f4", 3.0, "backup", "222", None), ("orphan", "s5", "f5", 4.0, "backup", "333", None),
            ("loose", "s6", "f6", 2.0, "imported", None, "fa")])
    migrate(database, migrations)
    with bind(database):
        rows, identities = library.listing(), library.identities()
    assert {row["id"]: row["slot"] for row in rows}["new"] == "latest"
    by_uid = {row["uid"]: row for row in identities}
    assert (by_uid["111"]["original_backup_id"], by_uid["111"]["folder_id"]) == ("imp", "fb")
    assert by_uid["333"]["latest_backup_id"] == "orphan"


def test_cutover_copies_an_old_file_with_its_identity_pointers(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_DIR", (tmp_path / PHONE).parent)
    _old_library(tmp_path / PHONE)
    database = _database(tmp_path, application_migrations())
    with bind(database):
        _check_sorted(library.listing(), library.identities())


# --- step 2: the slot rules as backups are filed -----------------------------------------------------

def _file(tmp_path, job, uid=None, name=None, kind=library.KIND_BACKUP):
    archive = tmp_path / f"{job}.tar.gz"
    archive.write_bytes(job.encode())
    return library.register(job, archive, {"phone": "PIXEL", "user_id": 11}, kind=kind,
                            identity_uid=uid, identity_name=name)["id"]


def _slots(uid):
    row = next(row for row in library.identities() if row["uid"] == uid)
    return row["original_backup_id"], row["latest_backup_id"]


def test_the_first_backup_is_both_slots_and_later_ones_replace_only_latest(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    first = _file(tmp_path, "one", "11111", "Ann")
    assert _slots("11111") == (first, first)
    assert next(row for row in library.identities() if row["uid"] == "11111")["name"] == "Ann"
    second = _file(tmp_path, "two", "11111")
    third = _file(tmp_path, "three", "11111", kind=library.KIND_BEFORE_RESTORE)
    assert _slots("11111") == (first, third)
    assert {row["id"]: row["slot"] for row in library.listing()} == {
        first: "original", second: "hidden", third: "latest"}


def test_a_backup_with_no_identity_replaces_nothing(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    kept = _file(tmp_path, "one", "11111")
    loose = _file(tmp_path, "two")
    assert _slots("11111") == (kept, kept)
    assert {row["id"]: row["slot"] for row in library.listing()}[loose] == "unidentified"


def test_an_unidentified_backup_that_gets_its_uid_is_latest_only_if_newest(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    old_loose = _file(tmp_path, "loose")
    current = _file(tmp_path, "current", "11111")
    library.set_backup_identity(old_loose, "11111")
    assert _slots("11111") == (current, current)  # older than Latest: a hidden copy
    library.reset_for_tests(tmp_path / "lib2")
    loose = _file(tmp_path, "loose2")
    library.set_backup_identity(loose, "22222")
    assert _slots("22222") == (loose, loose)


def test_use_original_needs_a_broken_latest_and_keeps_it_hidden(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    first = _file(tmp_path, "one", "11111")
    second = _file(tmp_path, "two", "11111")
    import pytest
    with pytest.raises(library.SlotError, match="not marked broken"):
        library.use_original("11111")
    assert library.mark_broken(second) and not library.mark_broken(second)
    rows = {row["uid"]: row for row in library.library_rows()["identities"]}
    assert rows["11111"]["can_use_original"] and rows["11111"]["backup"]["id"] == second
    assert library.use_original("11111") == {"original_backup_id": first, "latest_backup_id": first}
    assert {row["id"]: row["slot"] for row in library.listing()} == {first: "latest", second: "hidden"}
    with pytest.raises(library.SlotError, match="already"):
        library.use_original("11111")
    # A new good backup becomes Latest again.
    third = _file(tmp_path, "three", "11111")
    assert _slots("11111") == (first, third)


def test_a_broken_latest_is_replaced_by_any_backup(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    _file(tmp_path, "one", "11111")
    newest = _file(tmp_path, "two", "11111")
    library.mark_broken(newest)
    loose = _file(tmp_path, "older-file")
    with closing(library._connect()) as db, db:
        db.execute("UPDATE backups SET created = 0 WHERE id = ?", (loose,))
    library.set_backup_identity(loose, "11111")
    assert _slots("11111")[1] == loose


def test_a_reimport_becomes_latest_and_keeps_the_original(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    first = _file(tmp_path, "one", "11111")
    staged = tmp_path / "zip.tgz"
    staged.write_bytes(b"from the zip")
    import hashlib
    library.import_export("import-1", {"11111": ["Ann", "11111", "pw", ""]}, [{
        "backup_id": "imported1", "path": staged, "sha256": hashlib.sha256(b"from the zip").hexdigest(),
        "size": 12, "filename": "11111.tgz", "source_filename": "11111.tgz", "uid": "11111"}],
        collection=None, skipped=0)
    assert _slots("11111") == (first, "imported1")


def test_attention_flag_folder_and_remembered_reason(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    _file(tmp_path, "one", "11111")
    folder = library.create_folder("Batch")
    assert library.move_identities(["11111", "99999"], folder["id"]) == 1
    assert library.set_attention("11111", True, "  check   email ") and not library.set_attention("99999", True)
    library.remember_attention("11111", "Facebook locked this account.", 5.0)
    row = next(row for row in library.identities() if row["uid"] == "11111")
    assert (row["folder_id"], row["attention_note"], row["attention_last"], row["attention_last_at"]) == \
        (folder["id"], "check email", "Facebook locked this account.", 5.0)
    assert library.clear_remembered_attention({"11111"}) == 1
    library.set_attention("11111", False)
    row = next(row for row in library.identities() if row["uid"] == "11111")
    assert (row["attention_at"], row["attention_note"], row["attention_last"]) == (None, "", None)


def test_the_library_endpoint_reads_attention_from_account_health(tmp_path, monkeypatch):
    import json as json_module

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.core import module_registry
    from backend.modules.phone_manager import identities
    from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)
    from backend.modules.page_manager import library as page_library
    from backend.services import android_devices

    library.reset_for_tests(tmp_path / "lib")
    monkeypatch.setattr(page_library, "LIBRARY_DIR", tmp_path / "page_manager")
    monkeypatch.setattr(android_devices, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    for profile_id, uid in (("locked", "11111"), ("fine", "22222"), ("gone", "33333")):
        folder = tmp_path / "profiles" / profile_id
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json_module.dumps(
            {"id": profile_id, "name": profile_id, "account": {"facebook_uid": uid}}))
        _file(tmp_path, f"job-{profile_id}", uid)
    stages = {"locked": "attention", "fine": "ready", "gone": "attention"}
    monkeypatch.setattr(identities, "_history", lambda: {})
    monkeypatch.setattr(identities, "_health", lambda profile_id, config, history: {
        "stage": stages[profile_id], "reason": f"{profile_id} reason"})
    # The account "gone" is removed: its identity keeps the reason and becomes Unused.
    identities.keep_attention("gone")
    # A reason kept while the account was held once carried the hold; it is dropped on read, and saved.
    from backend.modules.phone_manager import router as phone_router
    library.remember_attention("33333", "gone reason" + phone_router.STALE_HOLD_SENTENCE, 5.0)
    import shutil
    shutil.rmtree(tmp_path / "profiles" / "gone")
    library.set_attention("22222", True, "check")

    app = FastAPI()
    module_registry.include_modules(app)
    api = TestClient(app)
    listing = api.get("/api/phone-manager/identities/library").json()
    assert listing["hidden_copies"] == {"count": 0, "bytes": 0}
    rows = {row["uid"]: row for row in listing["identities"]}
    assert rows["11111"]["location"] == "on_device" and rows["11111"]["flagged"]
    assert rows["11111"]["attention"]["system"] == {"profile_id": "locked", "reason": "locked reason"}
    assert rows["22222"]["attention"]["manual"]["note"] == "check" and rows["22222"]["attention"]["system"] is None
    assert rows["33333"]["location"] == "unused" and rows["33333"]["attention"]["last"] == {"reason": "gone reason", "at": 5.0}
    stored = next(row for row in library.library_rows()["identities"] if row["uid"] == "33333")
    assert (stored["attention_last"], stored["attention_last_at"]) == ("gone reason", 5.0)
    assert "password" not in rows["11111"] and rows["11111"]["backup"]["filename"]

    assert api.put("/api/phone-manager/identities/22222/attention", json={"on": False}).status_code == 200
    assert api.put("/api/phone-manager/identities/99999/attention", json={"on": True}).status_code == 404
    folder = library.create_folder("Shop")
    assert api.post("/api/phone-manager/identities/move", json={"uids": ["11111"], "folder_id": folder["id"]}).json() == {"moved": 1}
    assert api.post("/api/phone-manager/identities/move", json={"uids": ["11111"], "folder_id": "nope"}).status_code == 404
    assert api.post("/api/phone-manager/identities/11111/use-original").status_code == 409


def test_only_unused_identities_are_deleted_with_all_their_backups(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.core import module_registry
    from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)
    from backend.modules.phone_manager import router as pm_router

    library.reset_for_tests(tmp_path / "lib")
    kept = [_file(tmp_path, "a1", "11111"), _file(tmp_path, "a2", "11111")]
    used = _file(tmp_path, "b1", "22222")
    monkeypatch.setattr(pm_router, "_identity_use", lambda: {"22222": {"account": None, "where": "Pixel", "surface": "phone"}})
    monkeypatch.setattr(pm_router, "_pages_by_admin", lambda uids: {})
    app = FastAPI()
    module_registry.include_modules(app)
    api = TestClient(app)
    assert api.post("/api/phone-manager/identities/delete", json={"uids": ["11111", "22222"]}).status_code == 409
    assert len(library.listing()) == 3
    result = api.post("/api/phone-manager/identities/delete", json={"uids": ["11111"]}).json()
    assert result == {"deleted": ["11111"], "backups": 2, "missing": []}
    assert [row["id"] for row in library.listing()] == [used]
    assert not any((tmp_path / "lib" / f"{backup_id}.tar.gz").exists() for backup_id in kept)
    assert [row["uid"] for row in library.identities()] == ["22222"]


# --- step 6: freeing the space hidden copies take ----------------------------------------------------

def test_freeing_space_deletes_only_hidden_copies(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    original = _file(tmp_path, "one", "11111")
    middle = _file(tmp_path, "two", "11111")
    busy = _file(tmp_path, "three", "11111")
    latest = _file(tmp_path, "four", "11111")
    loose = _file(tmp_path, "loose")
    assert _slots("11111") == (original, latest)
    assert library.hidden_copies() == {"count": 2, "bytes": 8}  # "two" and "three"
    result = library.delete_hidden_copies(in_use={busy})
    assert result == {"deleted": 1, "bytes": 3, "skipped": 1}
    left = {row["id"] for row in library.listing()}
    assert left == {original, busy, latest, loose}
    assert not (tmp_path / "lib" / f"{middle}.tar.gz").exists()
    assert (tmp_path / "lib" / f"{original}.tar.gz").exists() and (tmp_path / "lib" / f"{latest}.tar.gz").exists()
    # With the restore finished, the last hidden copy goes too; nothing else ever does.
    assert library.delete_hidden_copies() == {"deleted": 1, "bytes": 5, "skipped": 0}
    assert library.hidden_copies() == {"count": 0, "bytes": 0}
    assert library.delete_hidden_copies() == {"deleted": 0, "bytes": 0, "skipped": 0}
    assert {row["id"] for row in library.listing()} == {original, latest, loose}


def test_a_broken_latest_replaced_by_use_original_can_be_freed(tmp_path):
    library.reset_for_tests(tmp_path / "lib")
    first = _file(tmp_path, "one", "11111")
    bad = _file(tmp_path, "two", "11111")
    library.mark_broken(bad)
    library.use_original("11111")
    assert library.delete_hidden_copies()["deleted"] == 1
    assert _slots("11111") == (first, first)


def test_an_account_on_a_phone_says_which_phone_user_it_is(tmp_path, monkeypatch):
    """The Library's Back up needs the phone and Android user of each On device account."""
    import json as json_module

    from backend.modules.phone_manager import router as pm_router
    from backend.services import android_devices

    library.reset_for_tests(tmp_path / "lib")
    monkeypatch.setattr(android_devices, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    for profile_id, uid, runtime in (("phone", "11111", {"kind": android_devices.ANDROID_RUNTIME, "device_serial": "PIXEL",
                                                         "android_user_id": 12, "android_user_name": "Twelve"}),
                                     ("pc", "22222", {})):
        folder = tmp_path / "profiles" / profile_id
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json_module.dumps(
            {"id": profile_id, "name": profile_id, "account": {"facebook_uid": uid}, "runtime": runtime}))
    library.observe("PIXEL", 14, 114, "33333", "Held", library.READ, "job-read")
    use = pm_router._identity_use()
    assert (use["11111"]["phone"], use["11111"]["user_id"], use["11111"]["surface"]) == ("PIXEL", 12, "phone")
    assert "phone" not in use["22222"] and use["22222"]["surface"] == "pc"
    assert (use["33333"]["account"], use["33333"]["phone"], use["33333"]["user_id"]) == (None, "PIXEL", 14)
