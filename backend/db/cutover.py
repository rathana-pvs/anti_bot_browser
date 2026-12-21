"""Resumable forward cutover for the settings domain, under the data-root lock."""

import hashlib
import json
from pathlib import Path
from time import time

from backend.db.backup import fsync_directory, private_candidate
from backend.db.core import Database


SETTINGS_FILES = {
    "manager": "manager_settings.json",
    "pc_identity": "pc_identity.json",
    "phone_manager": "phone_manager.json",
}


def _digest(raw: bytes | None) -> str | None:
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _decode(name: str, raw: bytes) -> dict:
    try:
        value = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"Cannot import invalid settings in {name}") from None
    if not isinstance(value, dict):
        raise RuntimeError(f"Cannot import non-object settings in {name}")
    return value


def settings_state(database: Database):
    with database.read() as db:
        return db.execute("SELECT * FROM storage_cutover WHERE domain='settings'").fetchone()


def _prepare(database: Database, generation: int, paths: dict[str, Path]):
    source = {key: _read(path) for key, path in paths.items()}
    for key, raw in source.items():
        if raw is not None:
            _decode(paths[key].name, raw)
    directory = database.path.parent / f"pre-db-backup-settings-{generation}"
    directory.mkdir(mode=0o700, exist_ok=True)
    hashes = {key: _digest(raw) for key, raw in source.items()}
    for key, raw in source.items():
        if raw is not None:
            with private_candidate(directory / paths[key].name) as temporary:
                temporary.write_bytes(raw)
    fsync_directory(directory.parent)
    with database.transaction() as db:
        db.execute("""INSERT INTO storage_cutover(domain,state,generation,source_hash,backup_path,updated_at)
                      VALUES ('settings','importing',?,?,?,?) ON CONFLICT(domain) DO UPDATE SET
                      state=excluded.state,generation=excluded.generation,source_hash=excluded.source_hash,
                      backup_path=excluded.backup_path,updated_at=excluded.updated_at""",
                   (generation, json.dumps(hashes), str(directory), time()))


def _import(database: Database, state, paths: dict[str, Path]):
    hashes = json.loads(state["source_hash"])
    directory = Path(state["backup_path"])
    values = {}
    for key, path in paths.items():
        raw = _read(path)
        if _digest(raw) != hashes[key]:
            raise RuntimeError(f"Legacy source changed while cutting over {path.name}")
        if raw is not None:
            snapshot = _read(directory / path.name)
            if snapshot is None or _digest(snapshot) != hashes[key]:
                raise RuntimeError(f"Missing or changed settings backup for {path.name}")
            values[key] = _decode(path.name, snapshot)
    with database.transaction() as db:
        for key in paths:
            db.execute("DELETE FROM settings WHERE key=?", (key,))
        db.executemany("INSERT INTO settings VALUES (?,?)", [(key, json.dumps(value)) for key, value in values.items()])
        db.execute("UPDATE storage_cutover SET state='imported',updated_at=? WHERE domain='settings'", (time(),))


def _retire(database: Database, state, paths: dict[str, Path]):
    with database.transaction() as db:
        db.execute("UPDATE storage_cutover SET state='retiring',updated_at=? WHERE domain='settings'", (time(),))
    hashes = json.loads(state["source_hash"])
    for key, path in paths.items():
        archived = path.with_name(f"{path.name}.{state['generation']}.migrated")
        raw = _read(path)
        archived_raw = _read(archived)
        if raw is None and _digest(archived_raw) == hashes[key]:
            continue
        if raw is None or _digest(raw) != hashes[key] or archived_raw is not None:
            raise RuntimeError(f"Legacy source changed before retiring {path.name}")
        path.chmod(0o600)
        path.rename(archived)
    fsync_directory(database.path.parent)
    with database.transaction() as db:
        db.execute("UPDATE storage_cutover SET state='db',updated_at=? WHERE domain='settings'", (time(),))


def publish_legacy_copies(database: Database, keys=None) -> None:
    """While settings live in the database, keep the files an older app version reads, rewritten
    byte for byte from the database. This version never reads them. An older version started after
    a downgrade finds the current settings and, above all, the same PC identity instead of minting
    a new one (phones it manages would then see a stranger). Their bytes equal the stored values,
    so a rollback export verifies them as its own copies."""
    with database.read() as db:
        values = dict(db.execute("SELECT key,value FROM settings"))
    for key, name in SETTINGS_FILES.items():
        if (keys is not None and key not in keys) or key not in values:
            continue
        path = database.path.parent / name
        raw = values[key].encode()
        if _read(path) == raw:
            continue
        with private_candidate(path) as temporary:
            temporary.write_bytes(raw)


def cutover_settings(database: Database) -> None:
    """Import legacy settings without serving readers until cutover is complete."""
    paths = {key: database.path.parent / name for key, name in SETTINGS_FILES.items()}
    state = settings_state(database)
    if state is None or state["state"] == "legacy":
        _prepare(database, 1 if state is None else state["generation"] + 1, paths)
        state = settings_state(database)
    if state["state"] == "importing":
        _import(database, state, paths)
        state = settings_state(database)
    if state["state"] in ("imported", "retiring"):
        _retire(database, state, paths)
    elif state["state"] != "db":
        raise RuntimeError("Finish the settings export before attempting forward cutover")


def export_settings(database: Database) -> None:
    """Publish the current settings as one recoverable legacy generation under the data-root lock."""
    with database.read() as db:
        if db.execute("SELECT 1 FROM storage_cutover WHERE domain<>'settings' AND state<>'legacy' LIMIT 1").fetchone():
            raise RuntimeError("Roll back the dependent domains before exporting settings")
    state = settings_state(database)
    if state is None or state["state"] == "legacy":
        return
    if state["state"] == "db":
        generation = state["generation"] + 1
        staging = database.path.parent / f"pre-db-backup-settings-export-{generation}"
        with database.transaction() as db:
            db.execute("UPDATE storage_cutover SET state='exporting',generation=?,backup_path=?,updated_at=? "
                       "WHERE domain='settings'", (generation, str(staging), time()))
        state = settings_state(database)

    staging = Path(state["backup_path"])
    if state["state"] == "exporting":
        staging.mkdir(mode=0o700, exist_ok=True)
        with database.read() as db:
            values = dict(db.execute("SELECT key,value FROM settings"))
        hashes = {}
        for key, name in SETTINGS_FILES.items():
            raw = values[key].encode() if key in values else None
            hashes[key] = _digest(raw)
            if raw is not None:
                with private_candidate(staging / name) as candidate:
                    candidate.write_bytes(raw)
        fsync_directory(staging.parent)
        with database.transaction() as db:
            db.execute("UPDATE storage_cutover SET state='exported',source_hash=?,updated_at=? WHERE domain='settings'",
                       (json.dumps(hashes), time()))
        state = settings_state(database)

    if state["state"] not in ("exported", "swapping"):
        raise RuntimeError("Finish importing settings before exporting them")
    if state["state"] == "exported":
        # A legacy copy a crash left behind an earlier save is refreshed, not treated as a conflict.
        publish_legacy_copies(database)
    hashes = json.loads(state["source_hash"])
    for key, name in SETTINGS_FILES.items():
        staged = _read(staging / name)
        target = _read(database.path.parent / name)
        if target is not None and _digest(target) != hashes[key]:
            raise RuntimeError(f"Legacy export conflicts with existing {name}")
        if _digest(staged) != hashes[key]:
            if staged is not None or _digest(target) != hashes[key] or state["state"] != "swapping":
                raise RuntimeError(f"Legacy export is missing a verified copy of {name}")
    with database.transaction() as db:
        db.execute("UPDATE storage_cutover SET state='swapping',updated_at=? WHERE domain='settings'", (time(),))
    for name in SETTINGS_FILES.values():
        if (staging / name).is_file():
            (staging / name).replace(database.path.parent / name)
    fsync_directory(staging)
    fsync_directory(database.path.parent)
    with database.transaction() as db:
        db.execute("UPDATE storage_cutover SET state='legacy',updated_at=? WHERE domain='settings'", (time(),))
