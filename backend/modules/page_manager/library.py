"""Page Manager's records: Facebook Pages and the identities (UIDs) that are their admins.

A Page is known by its numeric Page ID. A Page whose ID is not known yet (its link was never added)
has a local ID, `unlinked-…`, until it is: then it moves to the real ID (`pages.change_link`). An admin is a Facebook identity, by UID, not an account:
the identity may be an active account (PC or phone), only a backup, or neither. Where each admin
is right now is worked out when the Pages are read (see `pages`), never stored here.

Records live in `data/page_manager/pages.sqlite3`.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from backend.config import DATA_DIR

LIBRARY_DIR = DATA_DIR / "page_manager"
ID_RE = re.compile(r"[0-9]{5,30}")
# The ID of a Page saved before its Facebook ID is known.
LOCAL_PREFIX = "unlinked-"
LOCAL_ID_RE = re.compile(LOCAL_PREFIX + r"[0-9a-f]{12}")
# How a Page or an admin became known: entered by hand, because an account works as the Page, or
# because a warming visit saw the account switched into the Page.
MANUAL, ACCOUNT, SEEN = "manual", "account", "seen"
ACTIVE, ARCHIVED = "active", "archived"
MAX_TEXT = {"name": 120, "username": 80, "category": 80, "group_name": 60, "notes": 2000}

_lock = threading.Lock()

# Each entry upgrades the schema by one version; PRAGMA user_version records how far a library is.
MIGRATIONS = [
    """CREATE TABLE pages (
         page_id TEXT PRIMARY KEY, name TEXT NOT NULL, username TEXT, category TEXT,
         followers INTEGER, followers_seen_at TEXT, group_name TEXT, tags_json TEXT NOT NULL DEFAULT '[]',
         notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
         created REAL NOT NULL, updated REAL NOT NULL);
       CREATE TABLE page_admins (
         page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE, uid TEXT NOT NULL,
         role TEXT NOT NULL DEFAULT 'unknown', source TEXT NOT NULL,
         first_seen REAL NOT NULL, last_seen REAL, removed_at REAL,
         PRIMARY KEY (page_id, uid));
       CREATE INDEX page_admins_uid ON page_admins(uid);""",
    """ALTER TABLE pages ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';
       CREATE TABLE page_followers (
         page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE, seen_at TEXT NOT NULL,
         followers INTEGER NOT NULL, profile_id TEXT,
         PRIMARY KEY (page_id, seen_at));""",
    """CREATE TABLE page_restores (
         job_id TEXT PRIMARY KEY, page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
         uid TEXT NOT NULL, phone TEXT NOT NULL, user_id INTEGER NOT NULL, user_serial INTEGER NOT NULL,
         account_name TEXT NOT NULL, state TEXT NOT NULL, message TEXT, profile_id TEXT,
         created REAL NOT NULL, settled REAL);
       CREATE INDEX page_restores_admin ON page_restores(page_id, uid, created);""",
]
# The name a Page gets when it is found by a visit that could not read its name.
PLACEHOLDER_NAME = "Page {}"
USERNAME_RE = re.compile(r"[A-Za-z0-9.]{3,80}")


class PageError(ValueError):
    """A request that can't be applied; its message is shown to the person."""


def _connect() -> sqlite3.Connection:
    from backend.stores.library_connection import connect_library

    unified = connect_library("page_library", Path(LIBRARY_DIR) / "pages.sqlite3", "page_library")
    if unified is not None:
        return unified
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(Path(LIBRARY_DIR) / "pages.sqlite3", timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        with db:
            db.executescript(script)
            db.execute(f"PRAGMA user_version = {number}")
    return db


def is_local(page_id: str | None) -> bool:
    """Whether this is the local ID of a Page whose Facebook ID is not known yet."""
    return isinstance(page_id, str) and LOCAL_ID_RE.fullmatch(page_id) is not None


def new_local_id() -> str:
    return f"{LOCAL_PREFIX}{uuid.uuid4().hex[:12]}"


def parse_page_id(value: str) -> str:
    """A Page ID from what the person pasted: the number itself, or a Facebook link that carries it
    (`profile.php?id=…`, `/people/Name/…`, `/pages/Name/…`). A link with only a username has no ID."""
    text = (value or "").strip()
    if ID_RE.fullmatch(text):
        return text
    url = urlparse(text if "://" in text else f"https://{text}")
    if url.netloc and "facebook.com" in url.netloc.casefold():
        found = parse_qs(url.query).get("id", [])
        if len(found) == 1 and ID_RE.fullmatch(found[0]):
            return found[0]
        parts = [part for part in url.path.split("/") if part]
        if parts and parts[0].casefold() in ("people", "pages") and ID_RE.fullmatch(parts[-1]):
            return parts[-1]
    raise PageError("This link has only the Page's username, not its ID. Open the Page on Facebook and copy the "
                    "address while switched into it (profile.php?id=…), or find the Page ID under About → "
                    "Page transparency.")


def valid_uid(value: str) -> str:
    text = (value or "").strip()
    if not ID_RE.fullmatch(text):
        raise PageError("A Facebook UID is a number of 5 to 30 digits.")
    return text


def _text(field: str, value: Any, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise PageError(f"The Page needs a {field.replace('_', ' ')}.")
        return None
    text = " ".join(str(value).split()) if field != "notes" else str(value).strip()
    if required and not text:
        raise PageError(f"The Page needs a {field.replace('_', ' ')}.")
    if len(text) > MAX_TEXT[field]:
        raise PageError(f"The {field.replace('_', ' ')} is longer than {MAX_TEXT[field]} characters.")
    return text


def _page(row: sqlite3.Row) -> dict[str, Any]:
    page = dict(row)
    page["tags"] = json.loads(page.pop("tags_json") or "[]")
    return page


def _clean_tags(tags: Any) -> list[str]:
    if not isinstance(tags, list):
        raise PageError("Tags must be a list.")
    clean = []
    for tag in tags:
        text = " ".join(str(tag).split())[:40]
        if text and text.casefold() not in (known.casefold() for known in clean):
            clean.append(text)
    return clean[:20]


def create_page(page_id: str, name: str, *, username: str | None = None, category: str | None = None,
                group_name: str | None = None, notes: str = "", tags: list | None = None,
                followers: int | None = None, followers_seen_at: str | None = None,
                source: str = MANUAL) -> dict[str, Any]:
    """Adds a Page. Without a page_id (its link is not known yet) it gets a local ID; a local ID given
    (from a Page export) is kept."""
    text = (page_id or "").strip()
    page_id = text if is_local(text) else parse_page_id(text) if text else new_local_id()
    record = {"source": source if source in (MANUAL, SEEN) else MANUAL, "page_id": page_id, "name": _text("name", name, required=True),
              "username": _text("username", username) or None, "category": _text("category", category) or None,
              "group_name": _text("group_name", group_name) or None, "notes": _text("notes", notes) or "",
              "tags_json": json.dumps(_clean_tags(tags or [])),
              "followers": followers if isinstance(followers, int) and followers >= 0 else None,
              "followers_seen_at": followers_seen_at if isinstance(followers, int) else None,
              "status": ACTIVE, "created": time.time(), "updated": time.time()}
    with _lock:
        db = _connect()
        try:
            with db:
                if db.execute("SELECT 1 FROM pages WHERE page_id = ?", (record["page_id"],)).fetchone():
                    raise PageError(f"Page {record['page_id']} is already in Page Manager.")
                db.execute(f"INSERT INTO pages ({', '.join(record)}) VALUES ({', '.join('?' * len(record))})",
                           tuple(record.values()))
                return _page(db.execute("SELECT * FROM pages WHERE page_id = ?", (record["page_id"],)).fetchone())
        finally:
            db.close()


def update_page(page_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for field in ("name", "username", "category", "group_name", "notes"):
        if field in changes:
            text = _text(field, changes[field], required=field == "name")
            values[field] = text if field in ("name", "notes") else (text or None)
    if "tags" in changes:
        values["tags_json"] = json.dumps(_clean_tags(changes["tags"]))
    if "status" in changes:
        if changes["status"] not in (ACTIVE, ARCHIVED):
            raise PageError("A Page is either active or archived.")
        values["status"] = changes["status"]
    with _lock:
        db = _connect()
        try:
            with db:
                if not db.execute("SELECT 1 FROM pages WHERE page_id = ?", (page_id,)).fetchone():
                    raise PageError("That Page is not in Page Manager.")
                if values:
                    values["updated"] = time.time()
                    db.execute(f"UPDATE pages SET {', '.join(f'{key} = ?' for key in values)} WHERE page_id = ?",
                               (*values.values(), page_id))
                return _page(db.execute("SELECT * FROM pages WHERE page_id = ?", (page_id,)).fetchone())
        finally:
            db.close()


def change_page_id(old: str, new: str) -> None:
    """Moves a Page to another ID (its link was wrong): the Page row, its admins, follower history
    and restores move together, in one transaction."""
    with _lock:
        db = _connect()
        try:
            with db:
                if not db.execute("SELECT 1 FROM pages WHERE page_id = ?", (old,)).fetchone():
                    raise PageError("That Page is not in Page Manager.")
                if db.execute("SELECT 1 FROM pages WHERE page_id = ?", (new,)).fetchone():
                    raise PageError(f"Page {new} is already in Page Manager. Delete one of the two first.")
                columns = [row["name"] for row in db.execute("PRAGMA table_info(pages)") if row["name"] != "page_id"]
                db.execute(f"INSERT INTO pages (page_id, {', '.join(columns)}) "
                           f"SELECT ?, {', '.join(columns)} FROM pages WHERE page_id = ?", (new, old))
                db.execute("UPDATE pages SET updated = ? WHERE page_id = ?", (time.time(), new))
                for table in ("page_admins", "page_followers", "page_restores"):
                    db.execute(f"UPDATE {table} SET page_id = ? WHERE page_id = ?", (new, old))
                db.execute("DELETE FROM pages WHERE page_id = ?", (old,))
        finally:
            db.close()


def delete_page(page_id: str) -> None:
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute("DELETE FROM pages WHERE page_id = ?", (page_id,))
        finally:
            db.close()


def get_page(page_id: str) -> dict[str, Any] | None:
    with _lock:
        db = _connect()
        try:
            row = db.execute("SELECT * FROM pages WHERE page_id = ?", (page_id,)).fetchone()
            return _page(row) if row else None
        finally:
            db.close()


def pages() -> list[dict[str, Any]]:
    """Every Page with its admin rows (removed ones included, marked)."""
    with _lock:
        db = _connect()
        try:
            rows = [_page(row) for row in db.execute("SELECT * FROM pages ORDER BY name COLLATE NOCASE, page_id")]
            admins: dict[str, list] = {}
            for row in db.execute("SELECT * FROM page_admins ORDER BY first_seen, uid"):
                admins.setdefault(row["page_id"], []).append(dict(row))
        finally:
            db.close()
    return [{**page, "admin_rows": admins.get(page["page_id"], [])} for page in rows]


def pages_by_admin(uids: set[str]) -> dict[str, list[dict[str, str]]]:
    """For each UID given, the Pages it is a current admin of (removed admins left out): {page_id, name}."""
    wanted = sorted(uid for uid in uids if uid)
    if not wanted:
        return {}
    with _lock:
        db = _connect()
        try:
            marks = ", ".join("?" * len(wanted))
            rows = db.execute(f"""SELECT a.uid, p.page_id, p.name FROM page_admins a JOIN pages p ON p.page_id = a.page_id
                                  WHERE a.removed_at IS NULL AND a.uid IN ({marks})
                                  ORDER BY p.name COLLATE NOCASE, p.page_id""", wanted).fetchall()
        finally:
            db.close()
    found: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        found.setdefault(row["uid"], []).append({"page_id": row["page_id"], "name": row["name"]})
    return found


def add_admin(page_id: str, uid: str, source: str = MANUAL) -> dict[str, Any]:
    """Adds an admin, or brings back one that was marked removed. Every admin is just an admin:
    Page Manager keeps no roles (the old role column is always 'admin' for new rows)."""
    uid = valid_uid(uid)
    with _lock:
        db = _connect()
        try:
            with db:
                if not db.execute("SELECT 1 FROM pages WHERE page_id = ?", (page_id,)).fetchone():
                    raise PageError("That Page is not in Page Manager.")
                now = time.time()
                db.execute("""INSERT INTO page_admins (page_id, uid, role, source, first_seen) VALUES (?, ?, 'admin', ?, ?)
                              ON CONFLICT(page_id, uid) DO UPDATE SET removed_at = NULL""",
                           (page_id, uid, source, now))
                return dict(db.execute("SELECT * FROM page_admins WHERE page_id = ? AND uid = ?", (page_id, uid)).fetchone())
        finally:
            db.close()


def import_admin(page_id: str, uid: str, *, source: str = MANUAL, first_seen: float | None = None,
                 last_seen: float | None = None, removed_at: float | None = None) -> bool:
    """An admin from a Page export, keeping its times. A new admin is added as it was (removed ones
    stay removed, as history). A known admin keeps its own removed state; only its first and last
    seen times widen. Says whether the admin was new."""
    uid = valid_uid(uid)
    source = source if source in (MANUAL, ACCOUNT, SEEN) else MANUAL
    stamp = lambda value: float(value) if isinstance(value, (int, float)) and value > 0 else None
    first, last, removed = stamp(first_seen) or time.time(), stamp(last_seen), stamp(removed_at)
    with _lock:
        db = _connect()
        try:
            with db:
                if not db.execute("SELECT 1 FROM pages WHERE page_id = ?", (page_id,)).fetchone():
                    raise PageError("That Page is not in Page Manager.")
                known = db.execute("SELECT 1 FROM page_admins WHERE page_id = ? AND uid = ?", (page_id, uid)).fetchone()
                db.execute("""INSERT INTO page_admins (page_id, uid, role, source, first_seen, last_seen, removed_at)
                              VALUES (?, ?, 'admin', ?, ?, ?, ?)
                              ON CONFLICT(page_id, uid) DO UPDATE SET
                                first_seen = MIN(page_admins.first_seen, excluded.first_seen),
                                last_seen = MAX(COALESCE(page_admins.last_seen, 0), COALESCE(excluded.last_seen, 0))""",
                           (page_id, uid, source, first, last, removed))
                if known and last is None:
                    db.execute("UPDATE page_admins SET last_seen = NULL WHERE page_id = ? AND uid = ? AND last_seen = 0",
                               (page_id, uid))
                return known is None
        finally:
            db.close()


def page_by_username(username: str | None) -> str | None:
    """The Page ID of the one known Page with this username (case ignored), or None."""
    if not username or not USERNAME_RE.fullmatch(username):
        return None
    with _lock:
        db = _connect()
        try:
            rows = db.execute("SELECT page_id FROM pages WHERE username = ? COLLATE NOCASE", (username,)).fetchall()
        finally:
            db.close()
    return rows[0]["page_id"] if len(rows) == 1 else None


def record_seen(page_id: str, *, name: str | None = None, username: str | None = None,
                followers: int | None = None, seen_at: str | None = None, profile_id: str | None = None) -> None:
    """What a visit read on a known Page. A name the person gave is kept: only a placeholder name is
    replaced. A missing username is filled. A follower count newer than the Page's is kept, and each
    reading is added to the Page's follower history."""
    with _lock:
        db = _connect()
        try:
            with db:
                row = db.execute("SELECT * FROM pages WHERE page_id = ?", (page_id,)).fetchone()
                if row is None:
                    return
                values: dict[str, Any] = {}
                if name and row["name"] == PLACEHOLDER_NAME.format(page_id):
                    values["name"] = name[:MAX_TEXT["name"]]
                if username and not row["username"] and USERNAME_RE.fullmatch(username):
                    values["username"] = username
                if isinstance(followers, int) and followers >= 0 and seen_at:
                    if not row["followers_seen_at"] or seen_at > row["followers_seen_at"]:
                        values.update(followers=followers, followers_seen_at=seen_at)
                    db.execute("INSERT OR IGNORE INTO page_followers (page_id, seen_at, followers, profile_id) "
                               "VALUES (?, ?, ?, ?)", (page_id, seen_at, followers, profile_id))
                if values:
                    values["updated"] = time.time()
                    db.execute(f"UPDATE pages SET {', '.join(f'{key} = ?' for key in values)} WHERE page_id = ?",
                               (*values.values(), page_id))
        finally:
            db.close()


def admin_seen(page_id: str, uid: str, when: float | None = None) -> None:
    """A visit saw this identity working as the Page: it is an admin (added if new, with source
    `seen`), and its last-seen time moves forward. A removed admin seen again comes back."""
    uid = valid_uid(uid)
    when = when or time.time()
    with _lock:
        db = _connect()
        try:
            with db:
                if not db.execute("SELECT 1 FROM pages WHERE page_id = ?", (page_id,)).fetchone():
                    return
                db.execute("""INSERT INTO page_admins (page_id, uid, role, source, first_seen, last_seen)
                              VALUES (?, ?, 'admin', ?, ?, ?)
                              ON CONFLICT(page_id, uid) DO UPDATE SET removed_at = NULL,
                                last_seen = MAX(COALESCE(page_admins.last_seen, 0), excluded.last_seen)""",
                           (page_id, uid, SEEN, when, when))
        finally:
            db.close()


def follower_history(page_id: str, limit: int = 200) -> list[dict[str, Any]]:
    """The Page's follower readings, oldest first."""
    with _lock:
        db = _connect()
        try:
            rows = db.execute("SELECT seen_at, followers, profile_id FROM page_followers WHERE page_id = ? "
                              "ORDER BY seen_at DESC LIMIT ?", (page_id, limit)).fetchall()
        finally:
            db.close()
    return [dict(row) for row in reversed(rows)]


# --- restores of an admin from a backup (see `restore`) -------------------------------------------

def add_restore(record: dict[str, Any]) -> None:
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute(f"INSERT INTO page_restores ({', '.join(record)}) VALUES ({', '.join('?' * len(record))})",
                           tuple(record.values()))
        finally:
            db.close()


def restores(*, state: str | None = None) -> list[dict[str, Any]]:
    """Restore records, newest first; only those in `state` when given."""
    with _lock:
        db = _connect()
        try:
            query = "SELECT * FROM page_restores" + (" WHERE state = ?" if state else "") + " ORDER BY created DESC"
            return [dict(row) for row in db.execute(query, (state,) if state else ())]
        finally:
            db.close()


def settle_restore(job_id: str, state: str, message: str | None = None, profile_id: str | None = None) -> None:
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute("UPDATE page_restores SET state = ?, message = ?, profile_id = ?, settled = ? WHERE job_id = ?",
                           (state, message, profile_id, time.time(), job_id))
        finally:
            db.close()


def remove_admin(page_id: str, uid: str) -> None:
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute("DELETE FROM page_admins WHERE page_id = ? AND uid = ?", (page_id, uid))
        finally:
            db.close()
