import io
import json
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import identity_import, jobs, library
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401
from backend.services.web_gateway import GATEWAY_HEADER
from backend.tests.test_phone_manager_capture import wait_finished
from backend.tests.test_phone_manager_restore import hybrid_archive

BASE = "/api/phone-manager"


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setattr(identity_import, "MIN_FREE_BYTES", 0)
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "backups")
    monkeypatch.setattr(maintenance_jobs, "JOBS_FILE", tmp_path / "maintenance_jobs.json")
    monkeypatch.setattr(maintenance_jobs, "_jobs", None)
    app = FastAPI()
    module_registry.include_modules(app)
    return TestClient(app)


def export_zip(rows, *extras):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("export/accounts.txt", rows)
        for name, value in extras:
            bundle.writestr(name, value)
    return data.getvalue()


def import_zip(desktop, data):
    response = desktop.post(f"{BASE}/identities/import", content=data, headers={"content-type": "application/zip"})
    assert response.status_code == 202
    job_id = response.json()["id"]
    wait_finished(job_id)
    return desktop.get(f"{BASE}/jobs/{job_id}").json()


def backup(marker: bytes) -> bytes:
    return hybrid_archive({"files/marker": marker})


def stored_files():
    return sorted(path.name for path in library.LIBRARY_DIR.iterdir())


def test_import_files_accounts_with_credentials_and_backups_by_uid(desktop):
    library.upsert_identity("12345678", "Current name", "read")
    data = export_zip(
        "\ufeffOld name|12345678|secret-pass-1|SECRET2FA1\r\n"
        "New name|87654321|secret-pass-2|SECRET2FA2|extra-field\n"
        "No backup|55555|||\n",
        ("profiles/87654321.tar.gz", backup(b"new")), ("profiles/12345678.tgz", backup(b"old")),
        ("loose/unknown-99999.gz", backup(b"none")),
        ("device_info/87654321.tar.gz", b"not opened"),
    )
    response = desktop.post(f"{BASE}/identities/import", params={"collection": "  Batch   7 "}, content=data)
    assert response.status_code == 202
    job_id = response.json()["id"]
    wait_finished(job_id)
    result = desktop.get(f"{BASE}/jobs/{job_id}").json()
    assert result["state"] == "succeeded", result
    assert result["result"] == {"accounts": 3, "added": 2, "existing": 1, "backups_added": 3, "duplicates": 0,
                                "unmatched": 1, "ignored_files": 1}
    assert result["target"] == {} and not phone_reservations.reservations()

    identities = {row["uid"]: row for row in desktop.get(f"{BASE}/identities").json()}
    assert identities["12345678"]["name"] == "Current name"  # read from the phone: kept
    assert identities["87654321"]["has_password"] and identities["87654321"]["has_2fa"]
    assert not identities["55555"]["has_password"]
    assert identities["87654321"]["backups"] == 1 and identities["12345678"]["backups"] == 1
    saved = library.credentials("87654321")
    assert (saved["password"], saved["secret"], saved["extra"]) == ("secret-pass-2", "SECRET2FA2", ["extra-field"])
    assert library.credentials("12345678")["password"] == "secret-pass-1"

    revision = desktop.get(f"{BASE}/backups/revision").json()["revision"]
    assert revision and desktop.get(f"{BASE}/backups/revision").json()["revision"] == revision  # unchanged: same
    backups = {row["source_filename"]: row for row in desktop.get(f"{BASE}/backups").json()}
    assert set(backups) == {"profiles/87654321.tar.gz", "profiles/12345678.tgz", "loose/unknown-99999.gz"}
    assert backups["profiles/87654321.tar.gz"]["identity_uid"] == "87654321"
    assert backups["profiles/87654321.tar.gz"]["identity_name"] == "New name"
    assert backups["loose/unknown-99999.gz"]["identity_uid"] is None
    assert all(row["kind"] == "imported" and row["collection"] == "Batch 7" and row["phone"] is None
               for row in backups.values())
    for row in backups.values():
        path = library.archive_path(row)
        assert path.is_file() and oct(path.stat().st_mode & 0o777) == "0o600"
    # The library holds the database and the three backups: no staging, no copy of the ZIP.
    assert sorted(stored_files()) == sorted([f"{row['id']}.tar.gz" for row in backups.values()]
                                            + ["library.sqlite3", "staging"])
    assert not any((library.LIBRARY_DIR / "staging").iterdir())

    everything = json.dumps([result, desktop.get(f"{BASE}/identities").json(), desktop.get(f"{BASE}/backups").json(),
                             desktop.get(f"{BASE}/jobs").json()])
    assert "secret-pass" not in everything and "SECRET2FA" not in everything and "extra-field" not in everything

    # The imported backup can be chosen for a restore: its archive and identity resolve.
    source = jobs.resolve_source("phone_manager", backups["profiles/87654321.tar.gz"]["id"])
    assert source["account_uid"] == "87654321" and source["account_name"] == "New name"


def test_reimport_skips_duplicate_content_updates_logins_and_fills_a_missing_uid(desktop):
    same = backup(b"same")  # built once: gzip stamps the time, so two builds can differ
    first = import_zip(desktop, export_zip("Name|11111|one|", ("unknown.gz", same)))
    assert first["result"]["unmatched"] == 1
    again = import_zip(desktop, export_zip("Name|11111|two|2FA\nOther|22222", ("profiles/11111.gz", same),
                                           ("copy-11111.gz", same)))
    assert again["state"] == "succeeded", again
    assert again["result"]["backups_added"] == 0 and again["result"]["duplicates"] == 2
    [row] = library.listing()
    assert row["identity_uid"] == "11111"
    assert (library.credentials("11111")["password"], library.credentials("11111")["secret"]) == ("two", "2FA")
    # An empty password in a later TXT keeps the saved one.
    import_zip(desktop, export_zip("Name|11111||"))
    assert library.credentials("11111")["password"] == "two"


def test_the_same_backup_for_two_uids_stops_the_whole_import(desktop):
    same = backup(b"same")  # built once: gzip stamps the time, so two builds can differ
    import_zip(desktop, export_zip("A|11111", ("11111.gz", same)))
    before = stored_files()
    result = import_zip(desktop, export_zip("B|22222|pw|\nC|33333", ("22222.gz", same),
                                            ("33333.gz", backup(b"fresh"))))
    assert result["state"] == "failed" and "different Facebook ID" in result["error"]
    assert library.credentials("22222") is None and len(library.listing()) == 1
    assert stored_files() == before


@pytest.mark.parametrize(("data", "detail"), [
    (export_zip("Name|12345\nOther|12345"), "Duplicate account ID"),
    (export_zip("Name|12345\nBad row with a private value"), "Invalid account TXT line 2"),
    (export_zip("Name|12345", ("../other", b"outside")), "unsafe"),
    (export_zip("Name|12345", ("another.txt", b"extra")), "exactly one"),
    (export_zip("Name|12345", ("notes.md", b"extra")), "may hold only"),
    (export_zip("Name|12345|private-pass|\nBad|abc|private-pass"), "Invalid account TXT line 2"),
    (export_zip("Name|12345", ("12345.gz", b"not a gzip")), "12345.gz"),
    (export_zip("Name|12345", ("12345.gz", hybrid_archive({"lib/evil.so": b"x"}))), "unsafe"),
    (export_zip("Name|12345", ("12345.gz", hybrid_archive({"files/a": b"x"}, prefix="data/data/other/"))), "other than"),
    (b"not a zip", "not a readable ZIP"),
])
def test_invalid_exports_leave_no_partial_identities(desktop, data, detail):
    result = import_zip(desktop, data)
    assert result["state"] == "failed" and detail in result["error"]
    assert "private value" not in result["error"] and "private-pass" not in result["error"]
    assert not library.identities() and not library.listing()
    assert not (library.LIBRARY_DIR / "staging").exists() or not any((library.LIBRARY_DIR / "staging").iterdir())


def test_parse_accepts_long_cookie_fields_and_tabs_and_names_the_broken_rule():
    cookie = "c_user=61568152319436; xs=" + "x" * 3000 + ";"
    accounts = identity_import.parse_accounts(
        f"Jeremy Culbreth|61568152319436|pw|SECRET|mail@example.com|mailpw|{cookie}|November 2024|New York\n"
        "Lashawn\tHuston |\t100019158528265|pw|LEIQ 7QPR\n")
    assert accounts["61568152319436"][6] == cookie
    assert accounts["100019158528265"][:2] == ["Lashawn Huston", "100019158528265"]
    assert identity_import.parse_accounts("|12345|pw")["12345"][0] == ""  # a name is optional
    for text, reason in [("A|12345\nwrapped cookie tail", "no | separator"), ("A|12345\n" + "n" * 300 + "|12345", "name"),
                         ("A|12345\nB|12a45|private-pass", "UID"), ("A|12345|" + "p" * 2000, "field 3 is too long")]:
        with pytest.raises(identity_import.InvalidExport, match="line 2" if "\n" in text else "line 1") as info:
            identity_import.parse_accounts(text)
        assert reason in str(info.value) and "private-pass" not in str(info.value)


def test_accounts_json_is_preferred_over_a_broken_txt(desktop):
    listing = [{"name": "Json name", "uid": "61568152319436", "password": "pw-1", "2fa": "SECRET1",
                "email": "a@example.com", "passmail": "mailpw", "cookie": "c_user=61568152319436; xs=1|2;",
                "date created": "", "primary": ""},
               {"name": "", "uid": 100019158528265, "password": None, "2fa": "LEIQ 7QPR"}]
    data = export_zip("this|TXT line is broken\nand never read",
                      ("profiles/61568152319436.tar.gz", backup(b"json")),
                      ("accounts.json", json.dumps(listing).encode()))
    job_id = desktop.post(f"{BASE}/identities/import", content=data).json()["id"]
    wait_finished(job_id)
    result = desktop.get(f"{BASE}/jobs/{job_id}").json()
    assert result["state"] == "succeeded", result
    assert result["result"]["accounts"] == 2 and result["result"]["ignored_files"] == 1
    saved = library.credentials("61568152319436")
    assert saved["password"] == "pw-1" and saved["extra"][:3] == ["a@example.com", "mailpw", "c_user=61568152319436; xs=1|2;"]
    assert not library.credentials("100019158528265")["password"]


@pytest.mark.parametrize(("listing", "detail"), [
    (b"not json", "not valid JSON"),
    (b'{"x": 1}', "must be a list"),
    (b'[{"uid": "61568152319436"}, {"uid": "12a45", "password": "private-pass"}]', "account 2 in accounts.json: the UID (uid)"),
    (b'[{"uid": "12345"}, {"uid": "12345"}]', "Duplicate account ID"),
    (b'[{"uid": "12345", "password": {"private-pass": 1}}]', "not text"),
])
def test_invalid_accounts_json_names_the_account_not_its_values(desktop, listing, detail):
    result = import_zip(desktop, export_zip("Name|12345", ("accounts.json", listing)))
    assert result["state"] == "failed" and detail in result["error"], result
    assert "private-pass" not in result["error"] and not library.identities()


def test_refused_web_and_oversize_requests_never_start_a_job(desktop, monkeypatch):
    payload = export_zip("Name|12345678")
    assert desktop.post(f"{BASE}/identities/import", content=payload,
                        headers={GATEWAY_HEADER: "1"}).status_code == 403
    monkeypatch.setattr(identity_import, "MAX_UPLOAD_BYTES", 16)
    assert desktop.post(f"{BASE}/identities/import", content=payload).status_code == 413
    assert not maintenance_jobs.jobs(module=jobs.MODULE)
    assert not library.LIBRARY_DIR.exists()


def test_import_writes_all_or_none_and_recovers_committed_result(desktop):
    db = library._connect()
    try:
        with db:
            db.execute("""CREATE TRIGGER refuse_one BEFORE INSERT ON backups WHEN new.source_filename = 'second-22222.gz'
                          BEGIN SELECT RAISE(ABORT, 'test insertion failed'); END""")
    finally:
        db.close()
    failed = import_zip(desktop, export_zip("First|11111|pw|\nSecond|22222",
                                            ("first-11111.gz", backup(b"1")), ("second-22222.gz", backup(b"2"))))
    assert failed["state"] == "failed"
    assert not library.identities() and not library.listing()
    assert stored_files() == ["library.sqlite3", "staging"]
    assert not any((library.LIBRARY_DIR / "staging").iterdir())

    done = maintenance_jobs.create(jobs.MODULE, identity_import.OPERATION, {}, "Test commit")
    unfinished = maintenance_jobs.create(jobs.MODULE, identity_import.OPERATION, {}, "Test interruption")
    result = library.import_export(done["id"], {"11111": ["First", "11111", "", ""]}, [], collection=None, skipped=0)
    # A restart after a backup reached the library but before its record was committed.
    staging = library.staging_dir(unfinished["id"])
    orphan = "ab" * 16
    (library.LIBRARY_DIR / f"{orphan}.tar.gz").write_bytes(b"unrecorded")
    (staging / identity_import.MANIFEST).write_text(json.dumps([orphan]))
    assert jobs.reconcile() == []
    assert maintenance_jobs.get(done["id"])["result"] == result
    assert maintenance_jobs.get(unfinished["id"])["state"] == "interrupted"
    assert not (library.LIBRARY_DIR / f"{orphan}.tar.gz").exists() and not staging.exists()
    latest = desktop.get(f"{BASE}/jobs", params={"operation": identity_import.OPERATION, "limit": 2}).json()
    assert {row["id"] for row in latest} == {done["id"], unfinished["id"]}


def test_an_older_library_is_migrated_with_its_backups(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "old")
    db = library._connect()
    db.close()
    import sqlite3
    path = tmp_path / "old" / "library.sqlite3"
    path.unlink()
    raw = sqlite3.connect(path)
    for number, script in enumerate(library.MIGRATIONS[:4], start=1):
        raw.executescript(script)
        raw.execute(f"PRAGMA user_version = {number}")
    raw.execute("""INSERT INTO backups (id, sha256, filename, size, created, phone, user_id, job_id, version, identity_uid)
                   VALUES ('b1', 'abc', 'f.tar.gz', 1, 1.0, 'phone', 11, 'job-1', 1, '11111')""")
    raw.execute("INSERT INTO identity_imports VALUES ('import-1', 1, 0, 0)")
    raw.commit()
    raw.close()
    [row] = library.listing()
    assert (row["id"], row["phone"], row["user_id"], row["job_id"], row["identity_uid"], row["kind"]) == \
        ("b1", "phone", 11, "job-1", "11111", "backup")
    assert library.identity_import_result("import-1") == {"added": 1, "existing": 0, "ignored_files": 0}


def test_selected_backups_are_deleted_and_one_a_restore_uses_is_kept(desktop):
    import_zip(desktop, export_zip("A|11111\nB|22222", ("profiles/11111.gz", backup(b"a")),
                                   ("profiles/22222.gz", backup(b"b")), ("loose.gz", backup(b"c"))))
    rows = {row["source_filename"]: row for row in library.listing()}
    a, b, c = rows["profiles/11111.gz"], rows["profiles/22222.gz"], rows["loose.gz"]

    job = maintenance_jobs.create(jobs.MODULE, jobs.RESTORE, {"source": "phone_manager", "backup_id": c["id"]}, "restore")
    refused = desktop.post(f"{BASE}/backups/delete", json={"ids": [a["id"], c["id"]]})
    assert refused.status_code == 409
    assert len(library.listing()) == 3 and library.archive_path(a).is_file()
    maintenance_jobs.finish(job["id"], maintenance_jobs.SUCCEEDED)

    before = desktop.get(f"{BASE}/backups/revision").json()["revision"]
    response = desktop.post(f"{BASE}/backups/delete", json={"ids": [a["id"], b["id"], "nope"]})
    assert response.status_code == 200
    assert desktop.get(f"{BASE}/backups/revision").json()["revision"] != before  # the app sees the change
    assert sorted(response.json()["deleted"]) == sorted([a["id"], b["id"]]) and response.json()["missing"] == ["nope"]
    assert [row["id"] for row in library.listing()] == [c["id"]]
    assert not library.archive_path(a).exists() and not library.archive_path(b).exists()
    # The identities and their logins stay; only their backup counts drop.
    counts = {row["uid"]: row["backups"] for row in desktop.get(f"{BASE}/identities").json()}
    assert counts == {"11111": 0, "22222": 0}
    assert desktop.post(f"{BASE}/backups/delete", json={"ids": []}).status_code == 400
