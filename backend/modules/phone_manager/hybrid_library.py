"""Read-only access to Hybrid Phone Manager's backup library.

The library stays where Hybrid keeps it (`<data dir>/.runtime/backup-library/library.sqlite3`) and
stays Hybrid's: it is opened read-only and is never created, migrated or written here.

Credentials stay in Hybrid. The library's `accounts` table holds each account's password and 2FA
secret; nothing here selects them. Only whether one is stored is read, as a yes/no computed inside
SQLite, so the values never reach this process, its responses or its logs.

Hybrid records identities without the Android user serial, so every identity read from here is
`historical`: it says what Hybrid last saw on that phone user, not that the user is the same one.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from backend.config import DATA_DIR
from backend.services.profile_service import atomic_write_json

SETTINGS_FILE = DATA_DIR / "phone_manager.json"
LIBRARY_RELATIVE = Path(".runtime") / "backup-library" / "library.sqlite3"


class LibraryUnavailable(RuntimeError):
    pass


def _settings() -> dict[str, Any]:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def default_data_dir() -> Path:
    """Where an installed Hybrid keeps its data (the same rule as its desktop launcher)."""
    if os.environ.get("HPM_DATA_DIR"):
        return Path(os.environ["HPM_DATA_DIR"]).expanduser()
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").expanduser() / "hybrid-phone-manager"


def data_dir() -> Path:
    chosen = _settings().get("hybrid_data_dir")
    return Path(chosen).expanduser() if isinstance(chosen, str) and chosen else default_data_dir()


def set_data_dir(path: str | None) -> dict[str, Any]:
    """Saves where Hybrid's data is; None goes back to the installed default. The folder must
    already hold a library, so a typo can't silently show an empty one."""
    settings = _settings()
    if path:
        folder = Path(path).expanduser().resolve()
        if not (folder / LIBRARY_RELATIVE).is_file():
            raise LibraryUnavailable(f"No Hybrid backup library in {folder}.")
        settings["hybrid_data_dir"] = str(folder)
    else:
        settings.pop("hybrid_data_dir", None)
    atomic_write_json(SETTINGS_FILE, settings)
    return status()


def _connect() -> sqlite3.Connection:
    path = data_dir() / LIBRARY_RELATIVE
    if not path.is_file():
        raise LibraryUnavailable(f"No Hybrid backup library in {data_dir()}. Choose the folder Hybrid keeps its data in.")
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    except sqlite3.Error as exc:
        raise LibraryUnavailable(f"Hybrid's backup library could not be opened: {exc}") from exc
    db.row_factory = sqlite3.Row
    return db


def _read(query) -> Any:
    db = _connect()
    try:
        return query(db)
    except sqlite3.Error as exc:
        raise LibraryUnavailable(f"Hybrid's backup library could not be read: {exc}") from exc
    finally:
        db.close()


def status() -> dict[str, Any]:
    folder = data_dir()
    base = {"data_dir": str(folder), "default_data_dir": str(default_data_dir()),
            "custom": "hybrid_data_dir" in _settings()}
    try:
        counts = _read(lambda db: {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                                   for table in ("accounts", "backups", "history")})
    except LibraryUnavailable as exc:
        return {**base, "available": False, "reason": str(exc), "counts": None}
    return {**base, "available": True, "reason": None, "counts": counts}


# Selected columns only: never `SELECT *` from accounts, which holds the credentials.
_ACCOUNTS = """SELECT uid, name, password != '' AS has_password, secret != '' AS has_2fa
               FROM accounts ORDER BY name, uid"""


def listing() -> dict[str, Any]:
    """Accounts, backups with their capture and restore history: what Hybrid's Backups page shows."""
    def query(db):
        accounts = [{"uid": row["uid"], "name": row["name"], "has_password": bool(row["has_password"]),
                     "has_2fa": bool(row["has_2fa"])} for row in db.execute(_ACCOUNTS)]
        history: dict[str, list] = {}
        for row in db.execute("""SELECT backup_id, device_kind, device_id, device_name, serial, user_id,
                                        user_name, status, restored
                                 FROM history ORDER BY restored DESC, id DESC"""):
            history.setdefault(row["backup_id"], []).append(dict(row))
        captures = {row["backup_id"]: dict(row) for row in db.execute(
            """SELECT backup_id, device_kind, device_id, device_name, serial, user_id, user_name
               FROM captures""")}
        backups = []
        for row in db.execute("""SELECT id, filename, size, collection, uploaded, account_uid
                                 FROM backups ORDER BY uploaded DESC, filename"""):
            item = dict(row)
            item["history"] = history.get(row["id"], [])
            item["restores"] = sum(entry["status"] == "success" for entry in item["history"])
            item["capture"] = captures.get(row["id"])
            backups.append(item)
        return {"accounts": accounts, "backups": backups}
    return _read(query)


def identities_for_phone(serials: set[str]) -> dict[int, dict[str, Any]]:
    """The identity Hybrid last recorded for each Android user on this phone, by user ID.

    A phone is matched by any of its serials or aliases. The newest record wins; a failed restore
    means Hybrid no longer knows who is on that user."""
    def query(db):
        events = db.execute("""
            SELECT h.device_kind, h.device_id, h.serial AS device_serial, h.user_id, h.status,
                   h.restored AS recorded_at, b.account_uid AS uid, a.name, 'restore' AS source
            FROM history h JOIN backups b ON b.id = h.backup_id
            LEFT JOIN accounts a ON a.uid = b.account_uid
            UNION ALL
            SELECT c.device_kind, c.device_id, c.serial, c.user_id, 'success', b.uploaded,
                   b.account_uid, a.name, 'backup'
            FROM captures c JOIN backups b ON b.id = c.backup_id
            LEFT JOIN accounts a ON a.uid = b.account_uid
            UNION ALL
            SELECT device_kind, device_id, NULL, user_id, 'success', scanned, uid, name, 'phone'
            FROM account_scans
            ORDER BY recorded_at DESC""")
        result: dict[int, dict[str, Any]] = {}
        for event in events:
            if event["device_kind"] != "physical":
                continue
            if event["device_id"] not in serials and event["device_serial"] not in serials:
                continue
            user_id = event["user_id"]
            if user_id in result:
                continue
            succeeded = event["status"] == "success"
            result[user_id] = {"uid": event["uid"] if succeeded else None,
                               "name": event["name"] if succeeded else None,
                               "source": event["source"] if succeeded else "restore-failed",
                               "recorded_at": event["recorded_at"], "binding_status": "historical"}
        return result
    return _read(query)


def uids_with_backups(uids: set[str]) -> set[str]:
    """The UIDs among `uids` that have at least one backup in Hybrid's library."""
    if not uids:
        return set()
    marks = ", ".join("?" * len(uids))
    return _read(lambda db: {row[0] for row in db.execute(
        f"SELECT DISTINCT account_uid FROM backups WHERE account_uid IN ({marks})", tuple(uids))})


def backup_file(backup_id: str) -> tuple[Path, dict[str, Any]]:
    """A Hybrid backup's archive and what Hybrid knows about it, for a restore. The archive is only
    read (copied by the caller); its checksum must still match Hybrid's record."""
    def query(db):
        return db.execute("""SELECT b.id, b.filename, b.size, b.sha256, b.account_uid, a.name AS account_name
                             FROM backups b LEFT JOIN accounts a ON a.uid = b.account_uid
                             WHERE b.id = ?""", (backup_id,)).fetchone()
    row = _read(query)
    if row is None:
        raise LibraryUnavailable("That backup is not in Hybrid's library.")
    return data_dir() / LIBRARY_RELATIVE.parent / f"{row['id']}.gz", dict(row)


def hybrid_running() -> int | None:
    """The process ID of a running Hybrid Phone Manager server, or None. Its desktop lock is held
    only while it starts, so the server process itself is looked for: any `manager.py` beside
    Hybrid's `facebook_restore.py`, whatever data folder it uses, since the phones are shared."""
    import psutil
    for process in psutil.process_iter(["pid", "cmdline", "cwd"]):
        try:
            cmdline = process.info.get("cmdline") or []
            for arg in cmdline[1:3]:
                if not arg.endswith("manager.py"):
                    continue
                script = Path(arg) if Path(arg).is_absolute() else Path(process.info.get("cwd") or "/") / arg
                if (script.parent / "facebook_restore.py").is_file():
                    return process.info["pid"]
        except (psutil.Error, OSError, TypeError):
            continue
    return None
