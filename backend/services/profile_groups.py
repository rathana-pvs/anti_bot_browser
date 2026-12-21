"""Persist empty profile groups independently of profile membership."""
import json
import threading

from backend.config import DATA_DIR, PROFILES_DIR
from backend.services.profile_service import atomic_write_json
from backend.stores import accounts as account_store
from backend.db.runtime import database_for, transaction_for

GROUPS_FILE = DATA_DIR / "profile_groups.json"
_groups_lock = threading.Lock()


def list_groups() -> list[str]:
    names = _registered_groups()
    # Keep membership created by older versions available in group pickers.
    # One read for every account (the groups list is polled), not one per account.
    for _profile_dir, config in account_store.inventory(PROFILES_DIR):
        name = config.get("group", "") if isinstance(config, dict) else ""
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return sorted(set(names), key=str.casefold)


def create_group(name: str) -> str:
    with _groups_lock:
        names = list_groups()
        if any(existing.casefold() == name.casefold() for existing in names):
            raise ValueError("A group with this name already exists")
        _write_groups(sorted([*names, name], key=str.casefold))
        return name


def _registered_groups() -> list[str]:
    if database := database_for("accounts", GROUPS_FILE):
        with database.read() as db:
            row = db.execute("SELECT value FROM settings WHERE key='profile_groups'").fetchone()
            return json.loads(row[0]).get("groups", []) if row else []
    if not GROUPS_FILE.exists():
        return []
    return json.loads(GROUPS_FILE.read_text(encoding="utf-8"))["groups"]


def _write_groups(groups):
    if database := database_for("accounts", GROUPS_FILE):
        with database.transaction() as db:
            db.execute("INSERT INTO settings VALUES ('profile_groups',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps({"groups": groups}),))
            database.changed("accounts")
    else:
        atomic_write_json(GROUPS_FILE, {"groups": groups})


def _reassign_members(old: str, new: str) -> int:
    """Point every account in folder `old` at `new` ("" means no folder). Returns how many moved."""
    moved = 0
    for profile_dir in account_store.directories(PROFILES_DIR):
        try:
            config = account_store.read(profile_dir)
        except (OSError, ValueError):
            continue
        name = config.get("group", "")
        if isinstance(name, str) and name.strip().casefold() == old.casefold():
            config["group"] = new
            account_store.write(profile_dir, config)
            moved += 1
    return moved


def rename_group(old: str, new: str) -> dict:
    with _groups_lock, transaction_for("accounts", GROUPS_FILE):
        names = list_groups()
        current = next((name for name in names if name.casefold() == old.casefold()), None)
        if current is None:
            raise LookupError("Folder not found")
        if any(name.casefold() == new.casefold() and name != current for name in names):
            raise ValueError("A folder with this name already exists")
        registered = [name for name in _registered_groups() if name.casefold() != current.casefold()]
        _write_groups(sorted([*registered, new], key=str.casefold))
        return {"name": new, "moved": _reassign_members(current, new)}


def delete_group(name: str) -> dict:
    """Remove the folder. Its accounts are kept and become unfiled."""
    with _groups_lock, transaction_for("accounts", GROUPS_FILE):
        current = next((existing for existing in list_groups() if existing.casefold() == name.casefold()), None)
        if current is None:
            raise LookupError("Folder not found")
        registered = [existing for existing in _registered_groups() if existing.casefold() != current.casefold()]
        _write_groups(registered)
        return {"name": current, "unfiled": _reassign_members(current, "")}
