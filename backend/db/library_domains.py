"""Migration boundaries for the two local SQLite libraries."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from backend.db.domain_cutover import Domain


PHONE = "data/phone_manager/backups/library.sqlite3"
PAGE = "data/page_manager/pages.sqlite3"
# In foreign key order: identities name a folder, backups name an identity. An identity also names
# its Original and Latest backups; those two are filled in after the backups (see _ingest).
PHONE_TABLES = ("backup_folders", "identities", "backups", "restores", "observations", "identity_imports")
IDENTITY_BACKUPS = ("original_backup_id", "latest_backup_id")
PAGE_TABLES = ("pages", "page_admins", "page_followers", "page_restores")


def _versions(phone):
    if phone:
        from backend.modules.phone_manager.library import MIGRATIONS
    else:
        from backend.modules.page_manager.library import MIGRATIONS
    return MIGRATIONS


def library_migrations():
    from backend.db.migrate import sql_statements
    from backend.modules.phone_manager.library import STEPS_BEFORE_DEVICES

    # The database's step numbers are fixed once shipped: the library file's first steps, then the
    # database's own devices step, then every later library step in order.
    phone = list(_versions(True)[:STEPS_BEFORE_DEVICES])
    phone[4] = phone[4].replace("identity_uid TEXT, collection", "identity_uid TEXT REFERENCES identities(uid) ON DELETE SET NULL, collection")
    phone[5] = phone[5].replace("ADD COLUMN folder_id TEXT;", "ADD COLUMN folder_id TEXT REFERENCES backup_folders(id) ON DELETE SET NULL;")
    phone.append("""
        ALTER TABLE backups ADD COLUMN device_id TEXT REFERENCES devices(id);
        ALTER TABLE observations ADD COLUMN device_id TEXT REFERENCES devices(id);
        ALTER TABLE restores ADD COLUMN device_id TEXT REFERENCES devices(id);
        CREATE TRIGGER backup_device_after_insert AFTER INSERT ON backups
            BEGIN UPDATE backups SET device_id=(SELECT device_id FROM device_aliases WHERE alias=NEW.phone) WHERE id=NEW.id; END;
        CREATE TRIGGER observation_device_after_insert AFTER INSERT ON observations
            BEGIN UPDATE observations SET device_id=(SELECT device_id FROM device_aliases WHERE alias=NEW.phone) WHERE id=NEW.id; END;
        CREATE TRIGGER restore_device_after_insert AFTER INSERT ON restores
            BEGIN UPDATE restores SET device_id=(SELECT device_id FROM device_aliases WHERE alias=NEW.phone) WHERE job_id=NEW.job_id; END;
    """)
    phone.extend(_versions(True)[STEPS_BEFORE_DEVICES:])
    page = list(_versions(False))
    page.append("""CREATE VIEW page_admin_locations AS
        SELECT page_admins.page_id,page_admins.uid,accounts.profile_id,accounts.device_id,accounts.surface
        FROM page_admins LEFT JOIN accounts ON accounts.facebook_uid=page_admins.uid
        AND accounts.status IN ('active','on_hold') WHERE page_admins.removed_at IS NULL;""")
    return {"phone_library": tuple(sql_statements(step) for step in phone),
            "page_library": tuple(sql_statements(step) for step in page)}


def _upgrade(connection, phone):
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    steps = _versions(phone)
    if version > len(steps):
        raise RuntimeError("The local library comes from a newer build")
    for number, script in enumerate(steps[version:], version + 1):
        connection.executescript(script)
        connection.execute(f"PRAGMA user_version={number}")


def _ingest(root, database, *, phone):
    path = root / (PHONE if phone else PAGE)
    if not path.is_file():
        return {}
    tables = PHONE_TABLES if phone else PAGE_TABLES
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(":memory:")) as copy:
        source.backup(copy)
        _upgrade(copy, phone)
        copy.row_factory = sqlite3.Row
        results = {}
        pointers = []
        with database.transaction() as db:
            for table in tables:
                records = [dict(row) for row in copy.execute(f"SELECT * FROM {table}")]
                if table == "identities":
                    folders = {row[0] for row in db.execute("SELECT id FROM backup_folders")}
                    for record in records:
                        if record["folder_id"] not in folders:
                            record["folder_id"] = None
                        pointers.append((*(record[key] for key in IDENTITY_BACKUPS), record["uid"]))
                        record.update(dict.fromkeys(IDENTITY_BACKUPS))
                if table == "backups":
                    for key, parent, parent_key in (("identity_uid", "identities", "uid"), ("folder_id", "backup_folders", "id")):
                        valid = {row[0] for row in db.execute(f"SELECT {parent_key} FROM {parent}")}
                        for record in records:
                            if record[key] not in valid:
                                record[key] = None
                if records:
                    fields = tuple(records[0])
                    db.executemany(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                                   [tuple(record[key] for key in fields) for record in records])
                results[table] = len(records)
            if pointers:
                filed = {row[0] for row in db.execute("SELECT id FROM backups")}
                db.executemany("UPDATE identities SET original_backup_id=?, latest_backup_id=? WHERE uid=?",
                               [tuple(value if value in filed else None for value in row[:2]) + row[2:]
                                for row in pointers])
        return results


def _reset(database, *, phone):
    with database.transaction() as db:
        for table in reversed(PHONE_TABLES if phone else PAGE_TABLES):
            db.execute(f"DELETE FROM {table}")


def _export(database, *, phone):
    with TemporaryDirectory(prefix="automat-library-export-") as scratch:
        path = Path(scratch) / "library.sqlite3"
        with closing(sqlite3.connect(path)) as target:
            _upgrade(target, phone)
            with database.read() as source, target:
                for table in PHONE_TABLES if phone else PAGE_TABLES:
                    fields = tuple(row[1] for row in target.execute(f"PRAGMA table_info({table})"))
                    target.executemany(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                                       source.execute(f"SELECT {','.join(fields)} FROM {table}"))
        return {PHONE if phone else PAGE: path.read_bytes()}


PHONE_LIBRARY = Domain("phone_library", ("accounts", "queue"), lambda root: (root / PHONE,),
                       lambda root, db: _ingest(root, db, phone=True), lambda db: _reset(db, phone=True),
                       lambda db: _export(db, phone=True), frozenset({PHONE}))
PAGE_LIBRARY = Domain("page_library", ("accounts", "queue", "phone_library"), lambda root: (root / PAGE,),
                      lambda root, db: _ingest(root, db, phone=False), lambda db: _reset(db, phone=False),
                      lambda db: _export(db, phone=False), frozenset({PAGE}))
