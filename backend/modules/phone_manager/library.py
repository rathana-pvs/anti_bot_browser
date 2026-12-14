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
]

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
             note: str | None = None) -> dict[str, Any]:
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
                      "job_id": job_id, "version": version, "kind": kind, "note": note}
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
