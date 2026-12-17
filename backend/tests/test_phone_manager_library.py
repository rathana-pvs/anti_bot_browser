"""Phase 2 of the mini app plan: Hybrid's backup library read in place, read-only, without its
credentials ever leaving Hybrid, and identities shown as historical records of a phone user."""
import hashlib
import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.modules.phone_manager import hybrid_library
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)
from backend.services import android_devices
from backend.services.web_gateway import GATEWAY_HEADER

PASSWORD = "hunter2-do-not-leak"
SECRET = "JBSWY3DPEHPK3PXP-do-not-leak"
USB = "R58M12345ABC"
WIFI = "192.168.1.20:5555"

# Hybrid's own schema (backup_library.py), so the reader is tested against what Hybrid writes.
HYBRID_SCHEMA = """
CREATE TABLE accounts (uid TEXT PRIMARY KEY, name TEXT NOT NULL, password TEXT NOT NULL, secret TEXT NOT NULL,
                       extra_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE backups (id TEXT PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, filename TEXT NOT NULL,
                      size INTEGER NOT NULL, collection TEXT NOT NULL, uploaded REAL NOT NULL,
                      account_uid TEXT REFERENCES accounts(uid));
CREATE TABLE history (id INTEGER PRIMARY KEY, backup_id TEXT NOT NULL REFERENCES backups(id),
                      device_kind TEXT NOT NULL, device_id TEXT NOT NULL, device_name TEXT NOT NULL,
                      serial TEXT NOT NULL, user_id INTEGER NOT NULL, user_name TEXT NOT NULL,
                      status TEXT NOT NULL, restored REAL NOT NULL);
CREATE TABLE captures (backup_id TEXT PRIMARY KEY REFERENCES backups(id), device_kind TEXT NOT NULL,
                       device_id TEXT NOT NULL, device_name TEXT NOT NULL, serial TEXT NOT NULL,
                       user_id INTEGER NOT NULL, user_name TEXT NOT NULL, version INTEGER NOT NULL);
CREATE TABLE account_scans (device_kind TEXT NOT NULL, device_id TEXT NOT NULL, user_id INTEGER NOT NULL,
                            uid TEXT, name TEXT, scanned REAL NOT NULL, PRIMARY KEY(device_kind,device_id,user_id));
"""


@pytest.fixture
def hybrid(tmp_path, monkeypatch):
    """A Hybrid data folder with one phone's history, and automat_fb knowing that phone."""
    monkeypatch.setattr(hybrid_library, "SETTINGS_FILE", tmp_path / "phone_manager.json")
    monkeypatch.setenv("HPM_DATA_DIR", str(tmp_path / "hybrid"))
    path = tmp_path / "hybrid" / hybrid_library.LIBRARY_RELATIVE
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.executescript(HYBRID_SCHEMA)
    db.executemany("INSERT INTO accounts (uid, name, password, secret) VALUES (?,?,?,?)", [
        ("1001", "Alice", PASSWORD, SECRET), ("1002", "Bob", "", ""), ("1003", "Cara", PASSWORD, "")])
    db.executemany("INSERT INTO backups VALUES (?,?,?,?,?,?,?)", [
        ("b1", "h1", "alice.gz", 10, "main", 100.0, "1001"),
        ("b2", "h2", "bob.gz", 20, "main", 200.0, "1002"),
        ("b3", "h3", "cara.gz", 30, "main", 300.0, "1003")])
    # User 10: Alice restored over Wi-Fi, later a scan read Bob on it. User 11: Cara's restore failed.
    db.executemany("INSERT INTO history (backup_id, device_kind, device_id, device_name, serial, user_id,"
                   " user_name, status, restored) VALUES (?,?,?,?,?,?,?,?,?)", [
        ("b1", "physical", WIFI, "Pixel", WIFI, 10, "u10", "success", 400.0),
        ("b3", "physical", USB, "Pixel", USB, 11, "u11", "failed", 500.0),
        ("b1", "physical", "OTHERPHONE", "Other", "OTHERPHONE", 12, "u12", "success", 600.0)])
    db.execute("INSERT INTO account_scans VALUES ('physical', ?, 10, '1002', 'Bob', 450.0)", (USB,))
    db.execute("INSERT INTO captures VALUES ('b2', 'physical', ?, 'Pixel', ?, 13, 'u13', 1)", (USB, USB))
    db.commit()
    db.close()

    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    android_devices.DEVICES_FILE.write_text(json.dumps({"devices": {USB: {
        "serial": USB, "aliases": [USB, WIFI],
        "last_scan": {"scanned_at": "2026-12-14T00:00:00+00:00", "users": [
            {"user_id": 0, "name": "Owner", "user_serial": 0},
            {"user_id": 10, "name": "u10", "user_serial": 31},
            {"user_id": 11, "name": "u11", "user_serial": 32}]}}}}))
    return path


def client():
    app = FastAPI()
    module_registry.include_modules(app)
    return TestClient(app)


def test_credentials_never_leave_hybrid(hybrid):
    api = client()
    bodies = [api.get(url).text for url in ("/api/phone-manager/library", "/api/phone-manager/library/status",
                                            f"/api/phone-manager/phones/{USB}/identities")]
    for body in bodies:
        assert PASSWORD not in body and SECRET not in body
        assert '"password"' not in body and '"secret"' not in body
    accounts = {row["uid"]: row for row in api.get("/api/phone-manager/library").json()["accounts"]}
    assert accounts["1001"] == {"uid": "1001", "name": "Alice", "has_password": True, "has_2fa": True}
    assert accounts["1002"]["has_password"] is False and accounts["1003"]["has_2fa"] is False


def test_the_library_is_never_written(hybrid):
    before = hashlib.sha256(hybrid.read_bytes()).hexdigest()
    files_before = sorted(p.name for p in hybrid.parent.iterdir())
    api = client()
    api.get("/api/phone-manager/library")
    api.get("/api/phone-manager/library/status")
    api.get(f"/api/phone-manager/phones/{USB}/identities")
    assert hashlib.sha256(hybrid.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in hybrid.parent.iterdir()) == files_before


def test_a_missing_library_is_not_created(tmp_path, monkeypatch):
    monkeypatch.setattr(hybrid_library, "SETTINGS_FILE", tmp_path / "phone_manager.json")
    monkeypatch.setenv("HPM_DATA_DIR", str(tmp_path / "nowhere"))
    api = client()
    status = api.get("/api/phone-manager/library/status").json()
    assert status["available"] is False and "nowhere" in status["reason"]
    assert api.get("/api/phone-manager/library").status_code == 409
    assert not (tmp_path / "nowhere").exists()


def test_backups_carry_their_restore_history_and_capture(hybrid):
    backups = {item["id"]: item for item in client().get("/api/phone-manager/library").json()["backups"]}
    assert [item["id"] for item in backups.values()] == ["b3", "b2", "b1"]  # newest first
    assert backups["b1"]["restores"] == 2
    assert backups["b3"]["restores"] == 0 and backups["b3"]["history"][0]["status"] == "failed"
    assert backups["b2"]["capture"]["user_id"] == 13
    assert "sha256" not in backups["b1"]


def test_each_phone_user_shows_what_hybrid_last_recorded_through_any_alias(hybrid):
    users = {row["user_id"]: row for row in client().get(f"/api/phone-manager/phones/{WIFI}/identities").json()["users"]}
    # The newer scan (Bob) wins over the older Wi-Fi restore (Alice).
    assert users[10]["identity"] == {"uid": "1002", "name": "Bob", "source": "phone", "recorded_at": 450.0,
                                     "binding_status": "historical"}
    # A failed restore means Hybrid no longer knows who is there.
    assert users[11]["identity"]["uid"] is None and users[11]["identity"]["source"] == "restore-failed"
    assert users[0]["identity"] is None
    # Hybrid knows user 13 from a capture; the last scan did not see it. Another phone's user 12 is not here.
    assert users[13]["seen_in_last_scan"] is False and users[13]["identity"]["source"] == "backup"
    assert 12 not in users


def test_the_library_location_is_saved_only_where_a_library_exists(hybrid, tmp_path, monkeypatch):
    api = client()
    monkeypatch.setenv("HPM_DATA_DIR", str(tmp_path / "elsewhere"))
    assert api.get("/api/phone-manager/library/status").json()["available"] is False
    assert api.put("/api/phone-manager/library/location", json={"data_dir": str(tmp_path / "empty")}).status_code == 409
    saved = api.put("/api/phone-manager/library/location", json={"data_dir": str(tmp_path / "hybrid")}).json()
    assert saved["available"] and saved["custom"] and saved["counts"] == {"accounts": 3, "backups": 3, "history": 3}
    reset = api.put("/api/phone-manager/library/location", json={"data_dir": None}).json()
    assert reset["custom"] is False and reset["available"] is False


def test_library_routes_are_refused_through_the_web_gateway(hybrid):
    api = client()
    for url in ("/api/phone-manager/library", "/api/phone-manager/library/status",
                f"/api/phone-manager/phones/{USB}/identities"):
        assert api.get(url, headers={GATEWAY_HEADER: "1"}).status_code == 403
    assert api.put("/api/phone-manager/library/location", json={"data_dir": None},
                   headers={GATEWAY_HEADER: "1"}).status_code == 403


def test_an_unknown_phone_is_not_found(hybrid):
    assert client().get("/api/phone-manager/phones/NOPE123/identities").status_code == 404


def test_each_phone_user_shows_the_pages_its_identity_is_an_admin_of(hybrid, tmp_path, monkeypatch):
    from backend.modules.page_manager import library as page_library
    monkeypatch.setattr(page_library, "LIBRARY_DIR", tmp_path / "page_manager")
    page_library.create_page("61500000000111", "Trending Feed")
    page_library.create_page("61500000000222", "Gone Page")
    # The fixture's identities have short test UIDs, which the Pages page would refuse: written directly.
    db = page_library._connect()
    with db:
        db.execute("INSERT INTO page_admins (page_id, uid, source, first_seen) VALUES ('61500000000111', '1002', 'manual', 1)")
        db.execute("INSERT INTO page_admins (page_id, uid, source, first_seen, removed_at) "
                   "VALUES ('61500000000222', '1002', 'manual', 1, 2)")  # removed admins are not shown
    db.close()
    users = {row["user_id"]: row for row in client().get(f"/api/phone-manager/phones/{WIFI}/identities").json()["users"]}
    assert users[10]["pages"] == [{"page_id": "61500000000111", "name": "Trending Feed"}]
    assert users[0]["pages"] == []
