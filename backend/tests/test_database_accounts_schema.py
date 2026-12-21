import sqlite3
import json

import pytest

from backend.db.core import Database
from backend.db.account_import import stage_accounts
from backend.db.migrate import migrate, phase3_migrations
from backend.stores.sql_proxy_assignments import AssignmentRefused, assign
from backend.stores import accounts, sql_accounts


@pytest.fixture
def database(tmp_path):
    database = Database(tmp_path / "app.sqlite3")
    migrate(database, phase3_migrations())
    with database.transaction() as db:
        db.execute("INSERT INTO devices (id,kind) VALUES ('phone','phone')")
        db.execute("INSERT INTO accounts (profile_id,name,surface,device_id,android_user,android_user_serial,"
                   "facebook_uid,schema_version,created_at,updated_at) VALUES ('phone-account','Phone','phone','phone',10,20,'uid',5,0,0)")
        db.execute("INSERT INTO accounts (profile_id,name,surface,device_id,facebook_uid,schema_version,created_at,updated_at) "
                   "VALUES ('pc-account','PC','pc','pc','uid',5,0,0)")
    return database


def test_detachment_is_terminal_and_preserves_history(database):
    with database.transaction() as db:
        db.execute("UPDATE accounts SET status='detached',android_user=NULL,android_user_serial=NULL WHERE profile_id='phone-account'")
    with pytest.raises(sqlite3.IntegrityError, match="stays detached"):
        with database.transaction() as db:
            db.execute("UPDATE accounts SET status='active',android_user=11,android_user_serial=21 WHERE profile_id='phone-account'")
    with database.transaction() as db:
        db.execute("UPDATE accounts SET status='deleted' WHERE profile_id='phone-account'")
    with pytest.raises(sqlite3.IntegrityError, match="stays archived"):
        with database.transaction() as db:
            db.execute("UPDATE accounts SET status='active',android_user=11,android_user_serial=21 WHERE profile_id='phone-account'")


def test_phone_uid_uniqueness_allows_review_rows(database):
    sql = "INSERT INTO accounts (profile_id,name,surface,device_id,android_user,facebook_uid,status,schema_version,created_at,updated_at) " \
          "VALUES ('duplicate','Duplicate','phone','phone',11,'uid',?,5,0,0)"
    with database.transaction() as db:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(sql, ("on_hold",))
        db.execute(sql, ("review",))


def test_container_owners_accept_manual_operations_before_queue_cutover(database):
    with database.transaction() as db:
        db.execute("INSERT INTO container_owners (profile_id,state,token,operation_id,operation_kind,manager_id,"
                   "heartbeat_expires_at,hard_deadline_at,updated_at) VALUES "
                   "('pc-account','active','owner','manual:local','manual','manager',10,20,0)")
        assert db.execute("SELECT queue_execution_id FROM container_owners").fetchone()[0] is None


def test_confirmed_identity_can_join_only_owners_proxy_at_default_cap(database):
    with database.transaction() as db:
        db.executemany("INSERT INTO proxies (id,type,host,port,created_at,updated_at) VALUES (?,?,?,8080,0,0)",
                       [("owners", "socks5", "owner-host"), ("other", "socks5", "other-host")])
    assign(database, "pc-account", "owners")
    with pytest.raises(AssignmentRefused, match="reached its account limit"):
        assign(database, "phone-account", "owners")
    with pytest.raises(AssignmentRefused, match="owner's proxy"):
        assign(database, "phone-account", "other", confirmed_owner="pc-account")
    assign(database, "phone-account", "owners", confirmed_owner="pc-account")
    with database.read() as db:
        assert db.execute("SELECT used FROM proxy_usage WHERE proxy_id='owners'").fetchone()[0] == 2
        assert db.execute("SELECT shares_identity_with FROM accounts WHERE profile_id='phone-account'").fetchone()[0] == "pc-account"


def test_stage_keeps_proxy_authority_and_unresolved_maintenance(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    proxies = tmp_path / "proxies"
    proxies.mkdir()
    (proxies / "proxy_pool.json").write_text(json.dumps([{
        "id": "shared", "host": "pool", "port": 8080, "password": "pool-password", "profile_ids": ["wrong"],
    }]))
    (data / "android_devices.json").write_text(json.dumps({"devices": {"usb": {"aliases": ["wifi"]}}}))
    (data / "container_owners.json").write_text(json.dumps({"old-account": {
        "execution_id": "live:session", "state": "stopping", "token": "token", "manager_id": "manager",
        "heartbeat_expires_at": 10, "hard_deadline_at": 15, "used": True,
    }}))
    (data / "phone_reservations.json").write_text(json.dumps({"reservations": [{
        "phone": "wifi", "holder": "restore-job", "recovery": "review", "state": "interrupted", "pid": 42,
    }]}))
    (data / "maintenance_jobs.json").write_text(json.dumps({"jobs": [{
        "id": "restore-job", "module": "phone_manager", "operation": "restore",
        "state": "interrupted", "worker_pid": 42, "stage": "apply", "created_at": 0,
    }]}))
    for name, serial, date in (("first", "usb", 1), ("second", "wifi", 2)):
        profile_dir = tmp_path / "profiles" / name
        profile_dir.mkdir(parents=True)
        accounts.write(profile_dir, {"id": name, "created_at": date, "extra_field": "retained",
                                     "account": {"facebook_uid": "uid"},
                                     "runtime": {"kind": "android_user", "device_serial": serial, "android_user_id": 10},
                                     "network": {"proxy_id": "shared", "proxy_pass": "stale-password"}})
    db = Database(data / "app.sqlite3")
    migrate(db, phase3_migrations())
    assert stage_accounts(tmp_path, db)["review_accounts"] == 1
    with db.read() as sql:
        first, second, historical = sql.execute("SELECT * FROM accounts ORDER BY created_at DESC").fetchall()
        assert (first["profile_id"], first["status"]) == ("second", "review")
        assert (second["profile_id"], second["status"]) == ("first", "active")
        assert historical["status"] == "historical"
        assert json.loads(second["extra"])["extra_field"] == "retained"
        assert "stale-password" not in second["extra"]
        assert sql.execute("SELECT password FROM proxies").fetchone()[0] == "pool-password"
        assert sql.execute("SELECT device_id FROM phone_reservations").fetchone()[0] == second["device_id"]
        assert sql.execute("SELECT state FROM operations").fetchone()[0] == "needs_review"
        assert sql.execute("SELECT operation_kind FROM container_owners").fetchone()[0] == "live"
    config = sql_accounts.read(db, "first")
    assert config["network"]["proxy_pass"] == "pool-password"
    assert config["runtime"]["device_serial"] == "usb"
    assert config["extra_field"] == "retained"
    with pytest.raises(FileNotFoundError):
        sql_accounts.read(db, "second")
