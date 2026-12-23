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
    """CREATE TABLE IF NOT EXISTS identity_imports (
         job_id TEXT PRIMARY KEY, added INTEGER NOT NULL, existing INTEGER NOT NULL,
         ignored_files INTEGER NOT NULL);""",
    # Imported backups come from an export ZIP, not from a phone: no phone, user or job of their own.
    # SQLite cannot drop NOT NULL, so the table is rebuilt with the same rows.
    """CREATE TABLE backups_new (
         id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL,
         created REAL NOT NULL, phone TEXT, phone_label TEXT, user_id INTEGER,
         user_name TEXT, user_serial INTEGER, profile_id TEXT, profile_name TEXT,
         job_id TEXT UNIQUE, version INTEGER, kind TEXT NOT NULL DEFAULT 'backup', note TEXT,
         identity_uid TEXT, collection TEXT, source_filename TEXT, import_job_id TEXT);
       INSERT INTO backups_new (id, sha256, filename, size, created, phone, phone_label, user_id, user_name,
                                user_serial, profile_id, profile_name, job_id, version, kind, note, identity_uid)
         SELECT id, sha256, filename, size, created, phone, phone_label, user_id, user_name,
                user_serial, profile_id, profile_name, job_id, version, kind, note, identity_uid FROM backups;
       DROP TABLE backups;
       ALTER TABLE backups_new RENAME TO backups;
       CREATE INDEX backups_phone_user ON backups(phone, user_id, created);
       CREATE INDEX backups_identity ON backups(identity_uid);
       CREATE INDEX backups_sha256 ON backups(sha256);
       ALTER TABLE identity_imports ADD COLUMN result_json TEXT;""",
    # Folders the person files backups into. A backup is in one folder or none; deleting a folder
    # leaves its backups unfiled.
    """CREATE TABLE backup_folders (id TEXT PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL);
       CREATE UNIQUE INDEX backup_folders_name ON backup_folders(name COLLATE NOCASE);
       ALTER TABLE backups ADD COLUMN folder_id TEXT;
       CREATE INDEX backups_folder ON backups(folder_id);""",
    # The email Update email added and confirmed on the identity's Facebook account (Unix seconds).
    """ALTER TABLE identities ADD COLUMN email TEXT NOT NULL DEFAULT '';
       ALTER TABLE identities ADD COLUMN email_confirmed REAL;""",
    # The Library (docs/PHONE_LIBRARY_PLAN.md): the identity is the row. It is filed in a folder,
    # may carry a manual attention flag and the last attention reason its account had, and points
    # at two backups: Original (the import, or the first backup) and Latest (the one in use). Every
    # other backup of the identity is a hidden copy, kept on disk; a backup with no identity is
    # Unidentified. Nothing is deleted here.
    #
    # Existing identities are sorted in the same step: Original is the oldest import, else the
    # oldest backup; Latest the newest backup; the folder that of the newest filed backup. A UID a
    # backup names without an identity row (possible only in the pre-database file) gets one.
    """ALTER TABLE identities ADD COLUMN folder_id TEXT REFERENCES backup_folders(id) ON DELETE SET NULL;
       ALTER TABLE identities ADD COLUMN original_backup_id TEXT REFERENCES backups(id) ON DELETE SET NULL;
       ALTER TABLE identities ADD COLUMN latest_backup_id TEXT REFERENCES backups(id) ON DELETE SET NULL;
       ALTER TABLE identities ADD COLUMN attention_at REAL;
       ALTER TABLE identities ADD COLUMN attention_note TEXT NOT NULL DEFAULT '';
       ALTER TABLE identities ADD COLUMN attention_last TEXT;
       ALTER TABLE identities ADD COLUMN attention_last_at REAL;
       ALTER TABLE backups ADD COLUMN broken REAL;
       CREATE INDEX identities_folder ON identities(folder_id);
       INSERT INTO identities (uid, created, updated, source)
         SELECT identity_uid, MIN(created), MIN(created), 'backup' FROM backups
         WHERE identity_uid IS NOT NULL AND identity_uid NOT IN (SELECT uid FROM identities)
         GROUP BY identity_uid;
       UPDATE identities SET
         original_backup_id = (SELECT b.id FROM backups b WHERE b.identity_uid = identities.uid
                               ORDER BY b.kind = 'imported' DESC, b.created, b.id LIMIT 1),
         latest_backup_id = (SELECT b.id FROM backups b WHERE b.identity_uid = identities.uid
                             ORDER BY b.created DESC, b.id DESC LIMIT 1),
         folder_id = (SELECT b.folder_id FROM backups b
                      WHERE b.identity_uid = identities.uid AND b.folder_id IN (SELECT id FROM backup_folders)
                      ORDER BY b.created DESC, b.id DESC LIMIT 1);""",
]
# How many of MIGRATIONS ran in the pre-database library file before the database added its own
# step (devices); later steps run after that one there. See backend/db/library_domains.py.
STEPS_BEFORE_DEVICES = 7

# How an Android user's identity became known: read from its files, copied by a backup, or written
# by a restore (verified file by file). All three come from the phone itself.
READ, CAPTURED, RESTORED = "read", "captured", "restored"
_IDENTITY_PUBLIC = ("uid", "name", "notes", "created", "updated", "source", "email", "email_confirmed",
                    "folder_id", "original_backup_id", "latest_backup_id", "attention_at", "attention_note",
                    "attention_last", "attention_last_at")

# Where a backup stands in the Library: the identity's Original or Latest (a first backup is both,
# and reads as Latest), a hidden copy of an identity, or Unidentified (no identity known).
SLOT_LATEST, SLOT_ORIGINAL, SLOT_HIDDEN, SLOT_UNIDENTIFIED = "latest", "original", "hidden", "unidentified"
_SLOT_SQL = f"""CASE WHEN b.identity_uid IS NULL THEN '{SLOT_UNIDENTIFIED}'
                     WHEN i.latest_backup_id = b.id THEN '{SLOT_LATEST}'
                     WHEN i.original_backup_id = b.id THEN '{SLOT_ORIGINAL}'
                     ELSE '{SLOT_HIDDEN}' END"""

KIND_BACKUP = "backup"
KIND_BEFORE_RESTORE = "before_restore"
KIND_IMPORTED = "imported"


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _connect() -> sqlite3.Connection:
    from backend.stores.library_connection import connect_library

    unified = connect_library("phone_library", LIBRARY_DIR / "library.sqlite3", "phone_library")
    if unified is not None:
        return unified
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


def _file_slot(db: sqlite3.Connection, uid: str, backup_id: str) -> None:
    """Puts a backup of `uid` into its slots: Original when the identity has none, and Latest when
    it has none, its Latest is broken, or this backup is at least as new. The Latest it replaces
    becomes a hidden copy (kept, never shown). The caller holds the transaction."""
    db.execute("""UPDATE identities SET
                    original_backup_id = COALESCE(original_backup_id, :id),
                    latest_backup_id = CASE
                      WHEN latest_backup_id IS NULL OR latest_backup_id = :id THEN :id
                      WHEN (SELECT broken FROM backups WHERE id = latest_backup_id) IS NOT NULL THEN :id
                      WHEN (SELECT created FROM backups WHERE id = :id)
                           >= COALESCE((SELECT created FROM backups WHERE id = latest_backup_id), 0) THEN :id
                      ELSE latest_backup_id END
                  WHERE uid = :uid""", {"id": backup_id, "uid": uid})


def _ensure_identity(db: sqlite3.Connection, uid: str, name: str | None, source: str) -> None:
    now = _now()
    db.execute("""INSERT INTO identities (uid, name, created, updated, source) VALUES (?, ?, ?, ?, ?)
                  ON CONFLICT(uid) DO UPDATE SET name = COALESCE(identities.name, excluded.name)""",
               (uid, name, now, now, source))


def register(job_id: str, archive: Path, origin: dict[str, Any], *, kind: str = KIND_BACKUP,
             note: str | None = None, identity_uid: str | None = None, identity_name: str | None = None,
             preserve_source: bool = False, expected_sha256: str | None = None) -> dict[str, Any]:
    """Files a staged archive; returns its record. A job already filed returns its existing record.
    A restore job files at most one archive: the snapshot taken before it changed anything.

    `identity_uid` is what the archive itself was read to hold (a logged-in Facebook session). Such
    a backup becomes the identity's Latest (and its Original if it has none); one with no identity
    is Unidentified and replaces nothing."""
    with _lock:
        db = _connect()
        try:
            existing = db.execute("SELECT * FROM backups WHERE job_id = ?", (job_id,)).fetchone()
            if existing:
                return dict(existing)
            checksum = _sha256(archive)
            if expected_sha256 is not None and checksum != expected_sha256:
                raise ValueError("The staged backup no longer matches its recorded checksum.")
            backup_id = uuid.uuid4().hex
            version = db.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM backups WHERE phone = ? AND user_id = ?",
                                 (origin["phone"], origin["user_id"])).fetchone()[0]
            prefix = "before-restore" if kind == KIND_BEFORE_RESTORE else "facebook"
            filename = f"{prefix}-user-{origin['user_id']}-v{version}-{backup_id[:8]}.tar.gz"
            destination = LIBRARY_DIR / f"{backup_id}.tar.gz"
            record = {"id": backup_id, "sha256": checksum, "filename": filename,
                      "size": archive.stat().st_size, "created": time.time(), "phone": origin["phone"],
                      "phone_label": origin.get("phone_label"), "user_id": origin["user_id"],
                      "user_name": origin.get("user_name"), "user_serial": origin.get("user_serial"),
                      "profile_id": origin.get("profile_id"), "profile_name": origin.get("profile_name"),
                      "job_id": job_id, "version": version, "kind": kind, "note": note,
                      "identity_uid": identity_uid}
            if preserve_source:
                # Rollback still needs the staged archive. Both paths are on the
                # same filesystem, so a second link preserves it without copying.
                destination.hardlink_to(archive)
            else:
                archive.replace(destination)
            try:
                destination.chmod(0o600)
                with db:
                    if identity_uid:
                        _ensure_identity(db, identity_uid, identity_name, "capture")
                    db.execute(f"INSERT INTO backups ({', '.join(record)}) VALUES ({', '.join('?' * len(record))})",
                               tuple(record.values()))
                    if identity_uid:
                        _file_slot(db, identity_uid, backup_id)
            except Exception:
                if preserve_source:
                    destination.unlink()
                else:
                    destination.replace(archive)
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


def check_export_folder(folder: Path) -> None:
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError("Choose a folder that exists on this computer.")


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


MAX_NOTES = 2000


def clean_notes(notes: str | None) -> str:
    return (notes or "").strip()[:MAX_NOTES]


def identity_notes(uid: str) -> str:
    """The note kept about this Facebook identity; "" when none or the identity is unknown."""
    with _lock:
        db = _connect()
        try:
            row = db.execute("SELECT notes FROM identities WHERE uid = ?", (uid,)).fetchone()
        finally:
            db.close()
    return row["notes"] if row else ""


def set_identity_notes(uid: str, notes: str | None, *, only_if_empty: bool = False) -> bool:
    """Keeps a note about this Facebook identity, adding the identity if it is new. The note is
    the person's, not one account's: it stays when an account is deleted and shows on every backup
    of the identity. `only_if_empty` keeps a note already written. True when the note changed."""
    notes = clean_notes(notes)
    if only_if_empty and not notes:
        return False
    upsert_identity(uid, None, "note")
    with _lock:
        db = _connect()
        try:
            with db:
                query = "UPDATE identities SET notes = ?, updated = ? WHERE uid = ? AND notes != ?"
                changed = db.execute(query + (" AND notes = ''" if only_if_empty else ""),
                                     (notes, _now(), uid, notes)).rowcount
        finally:
            db.close()
    return bool(changed)


def set_email(uid: str, email: str, name: str | None = None) -> None:
    """Records the email confirmed on this identity's Facebook account, adding the identity if it is new."""
    upsert_identity(uid, name, "email_update")
    with _lock:
        db = _connect()
        try:
            with db:
                now = _now()
                db.execute("UPDATE identities SET email = ?, email_confirmed = ?, updated = ? WHERE uid = ?",
                           (email, now, now, uid))
        finally:
            db.close()


class ImportConflict(ValueError):
    """The ZIP cannot be filed as it is; nothing was filed."""


def _apply_library_fields(db: sqlite3.Connection, uids: list[str], folder_id: str | None,
                          library_fields: dict[str, dict[str, str]]) -> int:
    """Files imported identities: all into `folder_id` when the person chose one, else each into the
    folder its accounts.json names (made when missing). A note, an email or the person's attention
    mark from the ZIP fills only what is still empty. Returns how many folders were made."""
    made = 0
    by_name: dict[str, str] = {row["name"].casefold(): row["id"] for row in db.execute("SELECT id, name FROM backup_folders")}
    if folder_id is not None and folder_id not in by_name.values():
        raise FolderError("The folder chosen for the import no longer exists.")
    now = _now()
    for uid in uids:
        own = library_fields.get(uid, {})
        target = folder_id
        if target is None and own.get("folder"):
            try:
                name = _folder_name(own["folder"])
            except FolderError:
                name = None
            if name:
                target = by_name.get(name.casefold())
                if target is None:
                    target = uuid.uuid4().hex
                    db.execute("INSERT INTO backup_folders (id, name, created) VALUES (?, ?, ?)", (target, name, now))
                    by_name[name.casefold()] = target
                    made += 1
        if target is not None:
            db.execute("UPDATE identities SET folder_id = ? WHERE uid = ?", (target, uid))
        if own.get("notes"):
            db.execute("UPDATE identities SET notes = ? WHERE uid = ? AND notes = ''", (clean_notes(own["notes"]), uid))
        if own.get("confirmed_email"):
            db.execute("UPDATE identities SET email = ? WHERE uid = ? AND email = ''", (own["confirmed_email"][:320], uid))
        if own.get("attention"):
            note = " ".join(own["attention"].split())[:ATTENTION_NOTE_MAX]
            db.execute("UPDATE identities SET attention_at = ?, attention_note = ? WHERE uid = ? AND attention_at IS NULL",
                       (now, "" if note == ATTENTION_MARKED else note, uid))
    return made


# How the export writes an attention mark that has no note.
ATTENTION_MARKED = "Marked"


def import_export(job_id: str, accounts: dict[str, list[str]], staged: list[dict[str, Any]], *,
                  collection: str | None, skipped: int, folder_id: str | None = None,
                  library_fields: dict[str, dict[str, str]] | None = None) -> dict[str, int]:
    """Files an export ZIP all or nothing: identities by UID, then each staged backup. A backup
    whose content is already in the library is skipped (and gets this UID if it had none); the
    same content for two different UIDs stops the whole import. Each staged item is
    {path, sha256, size, filename, source_filename, uid}. Credentials never leave this table."""
    with _lock:
        db = _connect()
        linked: list[Path] = []
        try:
            with db:
                now = _now()
                added = existing = 0
                for uid, fields in accounts.items():
                    name, password, secret, extra = fields[0] or None, fields[2], fields[3], fields[4:]
                    row = db.execute("SELECT 1 FROM identities WHERE uid = ?", (uid,)).fetchone()
                    if row is None:
                        db.execute("""INSERT INTO identities (uid, name, password, secret, extra_json, created, updated, source)
                                      VALUES (?, ?, ?, ?, ?, ?, ?, 'import')""",
                                   (uid, name, password, secret, json.dumps(extra), now, now))
                        added += 1
                        continue
                    existing += 1
                    # A name read from the phone is kept; empty TXT fields keep what is saved.
                    db.execute("""UPDATE identities SET name = COALESCE(name, ?),
                                    password = CASE WHEN ? != '' THEN ? ELSE password END,
                                    secret = CASE WHEN ? != '' THEN ? ELSE secret END,
                                    extra_json = CASE WHEN ? != '[]' THEN ? ELSE extra_json END,
                                    updated = ? WHERE uid = ?""",
                               (name, password, password, secret, secret, json.dumps(extra), json.dumps(extra), now, uid))
                filed: dict[str, str | None] = {}
                backups_added = duplicates = unmatched = 0
                for item in staged:
                    uid, digest = item["uid"], item["sha256"]
                    if digest in filed:
                        known = filed[digest]
                        if uid and known and uid != known:
                            raise ImportConflict("The same backup appears for two different Facebook IDs.")
                        duplicates += 1
                        continue
                    old = db.execute("SELECT id, identity_uid FROM backups WHERE sha256 = ? ORDER BY created LIMIT 1",
                                     (digest,)).fetchone()
                    if old:
                        if uid and old["identity_uid"] and uid != old["identity_uid"]:
                            raise ImportConflict("A backup in the ZIP is already in the library for a different Facebook ID.")
                        if uid and not old["identity_uid"]:
                            db.execute("UPDATE backups SET identity_uid = ? WHERE id = ?", (uid, old["id"]))
                            _file_slot(db, uid, old["id"])
                        filed[digest] = uid or old["identity_uid"]
                        duplicates += 1
                        continue
                    destination = LIBRARY_DIR / f"{item['backup_id']}.tar.gz"
                    destination.hardlink_to(item["path"])
                    linked.append(destination)
                    destination.chmod(0o600)
                    db.execute("""INSERT INTO backups (id, sha256, filename, size, created, kind, identity_uid,
                                    collection, source_filename, import_job_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                               (item["backup_id"], digest, item["filename"], item["size"], now, KIND_IMPORTED, uid,
                                collection, item["source_filename"], job_id))
                    if uid:
                        # A re-import of a known identity becomes its Latest; its Original stays.
                        _file_slot(db, uid, item["backup_id"])
                    filed[digest] = uid
                    backups_added += 1
                    unmatched += uid is None
                folders_made = _apply_library_fields(db, list(accounts), folder_id, library_fields or {})
                result = {"accounts": len(accounts), "added": added, "existing": existing,
                          "backups_added": backups_added, "duplicates": duplicates, "unmatched": unmatched,
                          "ignored_files": skipped, **({"folders_made": folders_made} if folders_made else {})}
                db.execute("INSERT INTO identity_imports (job_id, added, existing, ignored_files, result_json) VALUES (?, ?, ?, ?, ?)",
                           (job_id, added, existing, skipped, json.dumps(result)))
            return result
        except Exception:
            for path in linked:
                path.unlink(missing_ok=True)
            raise
        finally:
            db.close()


def discard_unfiled(backup_ids: list[str]) -> None:
    """After an import stopped mid-filing: removes library files no record points to."""
    with _lock:
        db = _connect()
        try:
            for backup_id in backup_ids:
                if not db.execute("SELECT 1 FROM backups WHERE id = ?", (backup_id,)).fetchone():
                    (LIBRARY_DIR / f"{backup_id}.tar.gz").unlink(missing_ok=True)
        finally:
            db.close()


def identity_import_result(job_id: str) -> dict[str, int] | None:
    with _lock:
        db = _connect()
        try:
            result = db.execute("SELECT added, existing, ignored_files, result_json FROM identity_imports WHERE job_id = ?",
                                (job_id,)).fetchone()
            if result is None:
                return None
            if result["result_json"]:
                return json.loads(result["result_json"])
            return {key: result[key] for key in ("added", "existing", "ignored_files")}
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
    """One identity's saved credentials: for the desktop's reveal action, and for Update email, which
    types the password only when Facebook asks for it while adding an email."""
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
                if uid:
                    _ensure_identity(db, uid, None, "capture")
                changed = db.execute("UPDATE backups SET identity_uid = ? WHERE id = ? AND identity_uid IS NULL",
                                     (uid, backup_id)).rowcount
                if uid and changed:
                    # An Unidentified backup joins its identity: Latest only if it is the newest.
                    _file_slot(db, uid, backup_id)
        finally:
            db.close()


ATTENTION_NOTE_MAX = 500


def set_attention(uid: str, on: bool, note: str | None = None) -> bool:
    """The person's own attention flag on an identity, with an optional reason. Only the person
    clears it. Returns whether the identity exists."""
    cleaned = " ".join((note or "").split())[:ATTENTION_NOTE_MAX]
    with _lock:
        db = _connect()
        try:
            with db:
                return bool(db.execute(
                    "UPDATE identities SET attention_at = ?, attention_note = ? WHERE uid = ?",
                    (_now() if on else None, cleaned if on else "", uid)).rowcount)
        finally:
            db.close()


def remember_attention(uid: str, reason: str, at: float | None = None) -> None:
    """Keeps the attention reason an account of this identity had when it was removed, so a later
    restore warns about it. Cleared by `clear_remembered_attention` or by the person."""
    with _lock:
        db = _connect()
        try:
            with db:
                _ensure_identity(db, uid, None, "account")
                db.execute("UPDATE identities SET attention_last = ?, attention_last_at = ? WHERE uid = ?",
                           (reason[:ATTENTION_NOTE_MAX], at if at is not None else _now(), uid))
        finally:
            db.close()


def clear_remembered_attention(uids: set[str]) -> int:
    if not uids:
        return 0
    with _lock:
        db = _connect()
        try:
            with db:
                return sum(db.execute("""UPDATE identities SET attention_last = NULL, attention_last_at = NULL
                                         WHERE uid = ? AND attention_last IS NOT NULL""", (uid,)).rowcount
                           for uid in sorted(uids))
        finally:
            db.close()


def move_identities(uids: list[str], folder_id: str | None) -> int:
    """Files identities into a folder, or into none (Other). Folders are shared by On device and
    Unused, so an identity keeps its folder when it moves between them. Returns how many moved."""
    wanted = list(dict.fromkeys(uids))
    with _lock:
        db = _connect()
        try:
            if folder_id is not None and not db.execute("SELECT 1 FROM backup_folders WHERE id = ?", (folder_id,)).fetchone():
                raise FolderError("That folder no longer exists.")
            with db:
                return sum(db.execute("UPDATE identities SET folder_id = ? WHERE uid = ?", (folder_id, uid)).rowcount
                           for uid in wanted)
        finally:
            db.close()


def library_rows() -> dict[str, list[dict[str, Any]]]:
    """The Library's raw rows: every identity with its Latest (and, when broken, Original) backup,
    and the Unidentified backups. No credentials: only whether each is saved."""
    backup_fields = ("id", "filename", "size", "created", "kind", "phone", "phone_label", "user_id",
                     "user_name", "broken", "collection", "source_filename")
    with _lock:
        db = _connect()
        try:
            backups = {row["id"]: {key: row[key] for key in backup_fields}
                       for row in db.execute(f"SELECT {', '.join(backup_fields)} FROM backups")}
            hidden = dict(db.execute(
                """SELECT b.identity_uid, COUNT(*) FROM backups b JOIN identities i ON i.uid = b.identity_uid
                   WHERE b.id IS NOT i.latest_backup_id AND b.id IS NOT i.original_backup_id
                   GROUP BY b.identity_uid""").fetchall())
            rows = []
            for row in db.execute(f"""SELECT {', '.join(_IDENTITY_PUBLIC)}, password != '' AS has_password,
                                             secret != '' AS has_2fa FROM identities
                                      ORDER BY name COLLATE NOCASE, uid"""):
                record = {key: row[key] for key in _IDENTITY_PUBLIC}
                latest = backups.get(row["latest_backup_id"] or "")
                original = backups.get(row["original_backup_id"] or "")
                record.update(has_password=bool(row["has_password"]), has_2fa=bool(row["has_2fa"]),
                              backup=latest, hidden_copies=hidden.get(row["uid"], 0),
                              # Original is shown only to offer Use original: when Latest is broken.
                              can_use_original=bool(latest and latest["broken"] and original and not original["broken"]
                                                    and original["id"] != latest["id"]))
                rows.append(record)
            unidentified = [dict(row) for row in db.execute(
                f"""SELECT {', '.join(backup_fields)}, folder_id FROM backups WHERE identity_uid IS NULL
                    ORDER BY created DESC""")]
        finally:
            db.close()
    return {"identities": rows, "unidentified": unidentified}


_HIDDEN_SQL = """SELECT b.id, b.size FROM backups b JOIN identities i ON i.uid = b.identity_uid
                 WHERE b.id IS NOT i.latest_backup_id AND b.id IS NOT i.original_backup_id"""


def hidden_copies() -> dict[str, int]:
    """The older backups kept out of sight: every backup of a known identity that is neither its
    Original nor its Latest. {count, bytes}."""
    with _lock:
        db = _connect()
        try:
            count, size = db.execute(f"SELECT COUNT(*), COALESCE(SUM(size), 0) FROM ({_HIDDEN_SQL})").fetchone()
        finally:
            db.close()
    return {"count": count, "bytes": size}


def delete_hidden_copies(in_use: set[str] = frozenset()) -> dict[str, int]:
    """Frees disk space: deletes the hidden copies for good. Which backups are hidden is worked out
    again here, in the same transaction, so an Original or Latest is never deleted, even one that
    changed since the person looked. A copy a running restore still uses is skipped, not deleted.
    Hybrid's library and Unidentified backups are not touched. Returns {deleted, bytes, skipped}."""
    with _lock:
        db = _connect()
        try:
            with db:
                rows = db.execute(_HIDDEN_SQL).fetchall()
                doomed = [(row[0], row[1]) for row in rows if row[0] not in in_use]
                for backup_id, _size in doomed:
                    db.execute("DELETE FROM backups WHERE id = ?", (backup_id,))
            # Files go once their records are gone: a crash leaves only orphan files, never a record
            # whose archive is missing.
            for backup_id, _size in doomed:
                (LIBRARY_DIR / f"{backup_id}.tar.gz").unlink(missing_ok=True)
            return {"deleted": len(doomed), "bytes": sum(size for _, size in doomed), "skipped": len(rows) - len(doomed)}
        finally:
            db.close()


def delete_identities(uids: list[str], in_use: set[str] = frozenset()) -> dict[str, Any]:
    """Deletes identities for good: their saved login and every backup of theirs (Original, Latest
    and hidden copies), all or none. The caller has checked that nothing uses them. A backup a
    running restore still copies (`in_use`) stops the whole delete. Observations and restore
    history keep the UID as a record."""
    wanted = list(dict.fromkeys(uids))
    with _lock:
        db = _connect()
        try:
            marks = ", ".join("?" * len(wanted))
            found = [row[0] for row in db.execute(f"SELECT uid FROM identities WHERE uid IN ({marks})", wanted)] if wanted else []
            backup_ids = [row[0] for row in db.execute(
                f"SELECT id FROM backups WHERE identity_uid IN ({', '.join('?' * len(found))})", found)] if found else []
            busy = [backup_id for backup_id in backup_ids if backup_id in in_use]
            if busy:
                raise BackupInUse(busy)
            with db:
                for uid in found:
                    db.execute("UPDATE identities SET original_backup_id = NULL, latest_backup_id = NULL WHERE uid = ?", (uid,))
                for backup_id in backup_ids:
                    db.execute("DELETE FROM backups WHERE id = ?", (backup_id,))
                for uid in found:
                    db.execute("DELETE FROM identities WHERE uid = ?", (uid,))
            for backup_id in backup_ids:
                (LIBRARY_DIR / f"{backup_id}.tar.gz").unlink(missing_ok=True)
            return {"deleted": found, "backups": len(backup_ids),
                    "missing": [uid for uid in wanted if uid not in found]}
        finally:
            db.close()


class SlotError(ValueError):
    """Use original was asked of an identity it does not apply to."""


def mark_broken(backup_id: str) -> bool:
    """Records that a backup cannot be restored (its file is damaged, or is not a valid backup).
    It stays where it is: an identity's broken Latest is what offers Use original. Returns whether
    a backup was marked now."""
    with _lock:
        db = _connect()
        try:
            with db:
                return bool(db.execute("UPDATE backups SET broken = ? WHERE id = ? AND broken IS NULL",
                                       (_now(), backup_id)).rowcount)
        finally:
            db.close()


def use_original(uid: str) -> dict[str, Any]:
    """Makes the identity's Original the backup in use, because its Latest is broken. The broken
    Latest becomes a hidden copy (kept on disk). Nothing on a phone changes: restoring it is the
    person's next step. Returns the identity's new {original_backup_id, latest_backup_id}."""
    with _lock:
        db = _connect()
        try:
            with db:
                row = db.execute("""SELECT i.original_backup_id, i.latest_backup_id, l.broken AS latest_broken,
                                           o.broken AS original_broken
                                    FROM identities i LEFT JOIN backups l ON l.id = i.latest_backup_id
                                    LEFT JOIN backups o ON o.id = i.original_backup_id WHERE i.uid = ?""",
                                 (uid,)).fetchone()
                if row is None:
                    raise SlotError("That Facebook identity is not in the library.")
                if not row["original_backup_id"]:
                    raise SlotError("This identity has no original backup to go back to.")
                if row["original_backup_id"] == row["latest_backup_id"]:
                    raise SlotError("The original backup is already the one in use.")
                if row["latest_backup_id"] and row["latest_broken"] is None:
                    raise SlotError("The latest backup is not marked broken, so it stays the one in use.")
                if row["original_broken"] is not None:
                    raise SlotError("The original backup is broken too.")
                db.execute("UPDATE identities SET latest_backup_id = original_backup_id, updated = ? WHERE uid = ?",
                           (_now(), uid))
                return {"original_backup_id": row["original_backup_id"], "latest_backup_id": row["original_backup_id"]}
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


def current_holders(phone: str | None = None, *, include_identity_name: bool = False) -> list[dict[str, Any]]:
    """The newest observation of each Android user (phone, user ID and user serial): who it holds."""
    with _lock:
        db = _connect()
        try:
            columns = "o.*, i.name AS identity_name" if include_identity_name else "o.*"
            identity_join = "LEFT JOIN identities i ON i.uid = o.uid" if include_identity_name else ""
            query = f"""SELECT {columns} FROM observations o {identity_join}
                       WHERE o.id = (SELECT o2.id FROM observations o2 WHERE o2.phone = o.phone AND o2.user_id = o.user_id
                                     AND o2.user_serial IS o.user_serial ORDER BY o2.at DESC, o2.id DESC LIMIT 1)"""
            rows = db.execute(query + (" AND o.phone = ?" if phone else ""), (phone,) if phone else ()).fetchall()
            return [dict(row) for row in rows]
        finally:
            db.close()


def uids_with_backups(uids: set[str]) -> set[str]:
    """The UIDs among `uids` that have at least one backup in this library, of any age or kind."""
    if not uids:
        return set()
    with _lock:
        db = _connect()
        try:
            marks = ", ".join("?" * len(uids))
            rows = db.execute(f"SELECT DISTINCT identity_uid FROM backups WHERE identity_uid IN ({marks})",
                              tuple(uids)).fetchall()
        finally:
            db.close()
    return {row[0] for row in rows}


def phones_by_identity() -> dict[str, set[str]]:
    """Per UID, every phone it was ever seen on (reads, captures, restores) or backed up from."""
    with _lock:
        db = _connect()
        try:
            rows = db.execute("""SELECT uid, phone FROM observations WHERE uid IS NOT NULL
                                 UNION SELECT identity_uid, phone FROM backups
                                 WHERE identity_uid IS NOT NULL AND phone IS NOT NULL""").fetchall()
        finally:
            db.close()
    found: dict[str, set[str]] = {}
    for uid, phone in rows:
        found.setdefault(uid, set()).add(phone)
    return found


def listing() -> list[dict[str, Any]]:
    with _lock:
        db = _connect()
        try:
            return [dict(row) for row in db.execute(
                f"""SELECT b.*, i.name AS identity_name, COALESCE(i.notes, '') AS identity_notes, {_SLOT_SQL} AS slot
                    FROM backups b LEFT JOIN identities i ON i.uid = b.identity_uid
                    ORDER BY b.created DESC""")]
        finally:
            db.close()


def slot_summary() -> dict[str, Any]:
    """How the library is sorted into Original / Latest / hidden copies / Unidentified, and the
    identities whose backups were filed in more than one folder (the identity kept the newest)."""
    with _lock:
        db = _connect()
        try:
            counts = dict(db.execute(f"""SELECT {_SLOT_SQL} AS slot, COUNT(*) FROM backups b
                                         LEFT JOIN identities i ON i.uid = b.identity_uid GROUP BY slot""").fetchall())
            identities_total, with_latest, without_backup = db.execute(
                """SELECT COUNT(*), COUNT(latest_backup_id),
                          SUM(NOT EXISTS (SELECT 1 FROM backups b WHERE b.identity_uid = identities.uid))
                   FROM identities""").fetchone()
            split = [row[0] for row in db.execute(
                """SELECT b.identity_uid FROM backups b WHERE b.identity_uid IS NOT NULL AND b.folder_id IS NOT NULL
                   GROUP BY b.identity_uid HAVING COUNT(DISTINCT b.folder_id) > 1 ORDER BY b.identity_uid""")]
        finally:
            db.close()
    return {"identities": identities_total, "with_latest": with_latest, "without_backup": without_backup or 0,
            **{slot: counts.get(slot, 0) for slot in (SLOT_LATEST, SLOT_ORIGINAL, SLOT_HIDDEN, SLOT_UNIDENTIFIED)},
            "split_folders": split}


def delete_backups(backup_ids: list[str], in_use: set[str] = frozenset()) -> dict[str, list[str]]:
    """Deletes the named backups, their records and archives, all or none. An ID no record names
    is reported as missing; one in `in_use` (a restore still copying it) stops the whole delete.
    Identities, restore history and Hybrid's library are left as they are."""
    wanted = list(dict.fromkeys(backup_ids))
    with _lock:
        db = _connect()
        try:
            marks = ", ".join("?" * len(wanted))
            found = [row["id"] for row in db.execute(f"SELECT id FROM backups WHERE id IN ({marks})", wanted)] if wanted else []
            busy = [backup_id for backup_id in found if backup_id in in_use]
            if busy:
                raise BackupInUse(busy)
            with db:
                for backup_id in found:
                    # The database clears these itself; the pre-database file has no foreign keys.
                    db.execute("UPDATE identities SET original_backup_id = NULL WHERE original_backup_id = ?", (backup_id,))
                    db.execute("UPDATE identities SET latest_backup_id = NULL WHERE latest_backup_id = ?", (backup_id,))
                    db.execute("DELETE FROM backups WHERE id = ?", (backup_id,))
            # Files go once their records are gone: a crash here leaves only orphan files, never a
            # record whose archive is missing.
            for backup_id in found:
                (LIBRARY_DIR / f"{backup_id}.tar.gz").unlink(missing_ok=True)
            return {"deleted": found, "missing": [backup_id for backup_id in wanted if backup_id not in found]}
        finally:
            db.close()


FOLDER_NAME_MAX = 80


class FolderError(ValueError):
    """A folder name that is empty, too long or taken, or a folder that does not exist."""


def _folder_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise FolderError("Give the folder a name.")
    if len(cleaned) > FOLDER_NAME_MAX:
        raise FolderError(f"Folder names can be at most {FOLDER_NAME_MAX} characters.")
    return cleaned


def folders() -> list[dict[str, Any]]:
    """Every backup folder by name, with how many backups it holds."""
    with _lock:
        db = _connect()
        try:
            return [dict(row) for row in db.execute(
                """SELECT f.id, f.name, f.created, COUNT(b.id) AS backups FROM backup_folders f
                   LEFT JOIN backups b ON b.folder_id = f.id GROUP BY f.id ORDER BY f.name COLLATE NOCASE""")]
        finally:
            db.close()


def create_folder(name: str) -> dict[str, Any]:
    cleaned = _folder_name(name)
    with _lock:
        db = _connect()
        try:
            record = {"id": uuid.uuid4().hex, "name": cleaned, "created": _now()}
            try:
                with db:
                    db.execute("INSERT INTO backup_folders (id, name, created) VALUES (?, ?, ?)", tuple(record.values()))
            except sqlite3.IntegrityError as exc:
                raise FolderError(f"A folder named \u201c{cleaned}\u201d already exists.") from exc
            return {**record, "backups": 0}
        finally:
            db.close()


def rename_folder(folder_id: str, name: str) -> None:
    cleaned = _folder_name(name)
    with _lock:
        db = _connect()
        try:
            try:
                with db:
                    changed = db.execute("UPDATE backup_folders SET name = ? WHERE id = ?", (cleaned, folder_id)).rowcount
            except sqlite3.IntegrityError as exc:
                raise FolderError(f"A folder named \u201c{cleaned}\u201d already exists.") from exc
            if not changed:
                raise FolderError("That folder no longer exists.")
        finally:
            db.close()


def delete_folder(folder_id: str) -> int:
    """Removes a folder; its backups stay, unfiled. Returns how many it held."""
    with _lock:
        db = _connect()
        try:
            with db:
                moved = db.execute("UPDATE backups SET folder_id = NULL WHERE folder_id = ?", (folder_id,)).rowcount
                db.execute("UPDATE identities SET folder_id = NULL WHERE folder_id = ?", (folder_id,))
                if not db.execute("DELETE FROM backup_folders WHERE id = ?", (folder_id,)).rowcount:
                    raise FolderError("That folder no longer exists.")
            return moved
        finally:
            db.close()


class BackupInUse(ValueError):
    def __init__(self, backup_ids: list[str]):
        super().__init__("A restore is using one of these backups. Wait for it to finish.")
        self.backup_ids = backup_ids


def reset_for_tests(path: Path) -> None:
    global LIBRARY_DIR
    LIBRARY_DIR = path
