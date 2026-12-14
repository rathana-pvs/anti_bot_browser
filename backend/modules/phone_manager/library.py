"""Phone Manager's own backup library: captures made from this app.

Archives and their records live under `data/phone_manager/backups/`, private to this user. Hybrid's
library is a separate, read-only source (see `hybrid_library`); nothing here writes to it.

Archives use Hybrid's format (a gzip tar of `data/data/com.facebook.katana/...`), so either app can
restore them and Hybrid's records can be migrated in at cutover.

A capture is staged in its own folder and registered once its worker reports success. Registering
is idempotent per job, so finishing a job again after a restart never files it twice.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from backend.config import DATA_DIR

LIBRARY_DIR = DATA_DIR / "phone_manager" / "backups"

_lock = threading.Lock()

# Each entry upgrades the schema by one version; PRAGMA user_version records how far a library is.
MIGRATIONS = [
    """CREATE TABLE backups (
         id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL,
         created REAL NOT NULL, phone TEXT NOT NULL, phone_label TEXT, user_id INTEGER NOT NULL,
         user_name TEXT, user_serial INTEGER, profile_id TEXT, profile_name TEXT,
         job_id TEXT NOT NULL UNIQUE, version INTEGER NOT NULL);
       CREATE INDEX backups_phone_user ON backups(phone, user_id, created);""",
    # A restore saves the user's data first as a "before_restore" backup, and records what it wrote.
    """ALTER TABLE backups ADD COLUMN kind TEXT NOT NULL DEFAULT 'backup';
       ALTER TABLE backups ADD COLUMN note TEXT;
       CREATE TABLE restores (
         job_id TEXT PRIMARY KEY, phone TEXT NOT NULL, user_id INTEGER NOT NULL, user_serial INTEGER,
         source TEXT NOT NULL, backup_id TEXT NOT NULL, backup_filename TEXT,
         account_uid TEXT, account_name TEXT, snapshot_backup_id TEXT,
         detached_profile_id TEXT, finished REAL NOT NULL);
       CREATE INDEX restores_phone_user ON restores(phone, user_id, finished);""",
    # Facebook identities (credentials live here only) and what each Android user was seen to hold.
    """CREATE TABLE identities (
         uid TEXT PRIMARY KEY, name TEXT, password TEXT NOT NULL DEFAULT '', secret TEXT NOT NULL DEFAULT '',
         extra_json TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
         updated REAL NOT NULL, source TEXT NOT NULL);
       CREATE TABLE observations (
         id INTEGER PRIMARY KEY, phone TEXT NOT NULL, user_id INTEGER NOT NULL, user_serial INTEGER,
         uid TEXT, name TEXT, how TEXT NOT NULL, at REAL NOT NULL, job_id TEXT);
       CREATE INDEX observations_phone_user ON observations(phone, user_id, at);
       ALTER TABLE backups ADD COLUMN identity_uid TEXT;
       CREATE INDEX backups_identity ON backups(identity_uid);""",
]

# How an Android user's identity became known: read from its files, copied by a backup, or written
# by a restore (verified file by file). All three come from the phone itself.
READ, CAPTURED, RESTORED = "read", "captured", "restored"
_IDENTITY_PUBLIC = ("uid", "name", "notes", "created", "updated", "source")

KIND_BACKUP = "backup"
KIND_BEFORE_RESTORE = "before_restore"


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _connect() -> sqlite3.Connection:
    path = _private_dir(LIBRARY_DIR) / "library.sqlite3"
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    version = db.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        with db:
            db.executescript(script)
            db.execute(f"PRAGMA user_version = {number}")
    return db


def staging_dir(job_id: str) -> Path:
    return _private_dir(LIBRARY_DIR / "staging" / job_id)


def discard_staging(job_id: str) -> None:
    shutil.rmtree(LIBRARY_DIR / "staging" / job_id, ignore_errors=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def register(job_id: str, archive: Path, origin: dict[str, Any], *, kind: str = KIND_BACKUP,
             note: str | None = None, identity_uid: str | None = None) -> dict[str, Any]:
    """Files a staged archive; returns its record. A job already filed returns its existing record.
    A restore job files at most one archive: the snapshot taken before it changed anything."""
    with _lock:
        db = _connect()
        try:
            existing = db.execute("SELECT * FROM backups WHERE job_id = ?", (job_id,)).fetchone()
            if existing:
                return dict(existing)
            backup_id = uuid.uuid4().hex
            version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM backups WHERE phone = ? AND user_id = ?",
                                 (origin["phone"], origin["user_id"])).fetchone()[0]
            prefix = "before-restore" if kind == KIND_BEFORE_RESTORE else "facebook"
            filename = f"{prefix}-user-{origin['user_id']}-v{version}-{backup_id[:8]}.tar.gz"
            destination = LIBRARY_DIR / f"{backup_id}.tar.gz"
            record = {"id": backup_id, "sha256": _sha256(archive), "filename": filename,
                      "size": archive.stat().st_size, "created": time.time(), "phone": origin["phone"],
                      "phone_label": origin.get("phone_label"), "user_id": origin["user_id"],
                      "user_name": origin.get("user_name"), "user_serial": origin.get("user_serial"),
                      "profile_id": origin.get("profile_id"), "profile_name": origin.get("profile_name"),
                      "job_id": job_id, "version": version, "kind": kind, "note": note,
                      "identity_uid": identity_uid}
            archive.replace(destination)
            destination.chmod(0o600)
            try:
                with db:
                    db.execute(f"INSERT INTO backups ({', '.join(record)}) VALUES ({', '.join('?' * len(record))})",
                               tuple(record.values()))
            except Exception:
                destination.replace(archive)  # back to staging, so a retry can file it
                raise
            return record
        finally:
            db.close()


def get(backup_id: str) -> dict[str, Any] | None:
    with _lock:
        db = _connect()
        try:
            row = db.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
            return dict(row) if row else None
        finally:
            db.close()


def archive_path(backup: dict[str, Any]) -> Path:
    return LIBRARY_DIR / f"{backup['id']}.tar.gz"


def record_restore(entry: dict[str, Any]) -> None:
    """What a finished restore wrote into which user. Idempotent per job."""
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute(f"INSERT OR IGNORE INTO restores ({', '.join(entry)}) VALUES ({', '.join('?' * len(entry))})",
                           tuple(entry.values()))
        finally:
            db.close()


def restores_for_phone(phone: str) -> list[dict[str, Any]]:
    with _lock:
        db = _connect()
        try:
            return [dict(row) for row in db.execute(
                "SELECT * FROM restores WHERE phone = ? ORDER BY finished DESC", (phone,))]
        finally:
            db.close()


# --- identities --------------------------------------------------------------------------------------

def _now() -> float:
    return time.time()


def upsert_identity(uid: str, name: str | None, source: str, *, password: str | None = None,
                    secret: str | None = None, extra: list | None = None) -> None:
    """Adds an identity, or updates its name (and credentials when given). A known name is never
    replaced by an unknown one."""
    with _lock:
        db = _connect()
        try:
            with db:
                now = _now()
                db.execute("""INSERT INTO identities (uid, name, created, updated, source) VALUES (?, ?, ?, ?, ?)
                              ON CONFLICT(uid) DO UPDATE SET name = COALESCE(excluded.name, identities.name),
                                                             updated = excluded.updated""",
                           (uid, name, now, now, source))
                if password is not None or secret is not None or extra is not None:
                    db.execute("""UPDATE identities SET password = COALESCE(?, password), secret = COALESCE(?, secret),
                                  extra_json = COALESCE(?, extra_json) WHERE uid = ?""",
                               (password, secret, None if extra is None else json.dumps(extra), uid))
        finally:
            db.close()


def identities() -> list[dict[str, Any]]:
    """Every identity with its backups and the users it was last seen on. Credentials are never
    returned here: only whether each is saved."""
    with _lock:
        db = _connect()
        try:
            rows = [{**{key: row[key] for key in _IDENTITY_PUBLIC}, "has_password": bool(row["has_password"]),
                     "has_2fa": bool(row["has_2fa"]), "backups": row["backups"]}
                    for row in db.execute(f"""
                        SELECT {', '.join('i.' + key for key in _IDENTITY_PUBLIC)}, i.password != '' AS has_password,
                               i.secret != '' AS has_2fa,
                               (SELECT COUNT(*) FROM backups b WHERE b.identity_uid = i.uid) AS backups
                        FROM identities i ORDER BY i.name COLLATE NOCASE, i.uid""")]
        finally:
            db.close()
    holders: dict[str, list] = {}
    for held in current_holders():
        if held["uid"]:
            holders.setdefault(held["uid"], []).append(held)
    return [{**row, "on_users": holders.get(row["uid"], [])} for row in rows]


def credentials(uid: str) -> dict[str, Any] | None:
    """One identity's saved credentials, for the desktop's reveal action only."""
    with _lock:
        db = _connect()
        try:
            row = db.execute("SELECT uid, name, password, secret, extra_json FROM identities WHERE uid = ?", (uid,)).fetchone()
        finally:
            db.close()
    if row is None:
        return None
    return {"uid": row["uid"], "name": row["name"], "password": row["password"], "secret": row["secret"],
            "extra": json.loads(row["extra_json"] or "[]")}


def set_backup_identity(backup_id: str, uid: str | None) -> None:
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute("UPDATE backups SET identity_uid = ? WHERE id = ? AND identity_uid IS NULL", (uid, backup_id))
        finally:
            db.close()


def observe(phone: str, user_id: int, user_serial: int | None, uid: str | None, name: str | None, how: str,
            job_id: str | None = None) -> None:
    """Records what an Android user was seen to hold. Idempotent per job."""
    with _lock:
        db = _connect()
        try:
            with db:
                if job_id and db.execute("SELECT 1 FROM observations WHERE job_id = ?", (job_id,)).fetchone():
                    return
                db.execute("INSERT INTO observations (phone, user_id, user_serial, uid, name, how, at, job_id) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (phone, user_id, user_serial, uid, name, how, _now(), job_id))
        finally:
            db.close()


def current_holders(phone: str | None = None) -> list[dict[str, Any]]:
    """The newest observation of each Android user (phone, user ID and user serial): who it holds."""
    with _lock:
        db = _connect()
        try:
            query = """SELECT o.* FROM observations o
                       WHERE o.id = (SELECT o2.id FROM observations o2 WHERE o2.phone = o.phone AND o2.user_id = o.user_id
                                     AND o2.user_serial IS o.user_serial ORDER BY o2.at DESC, o2.id DESC LIMIT 1)"""
            rows = db.execute(query + (" AND o.phone = ?" if phone else ""), (phone,) if phone else ()).fetchall()
            return [dict(row) for row in rows]
        finally:
            db.close()


def listing() -> list[dict[str, Any]]:
    with _lock:
        db = _connect()
        try:
            return [dict(row) for row in db.execute("SELECT * FROM backups ORDER BY created DESC")]
        finally:
            db.close()


def reset_for_tests(path: Path) -> None:
    global LIBRARY_DIR
    LIBRARY_DIR = path
