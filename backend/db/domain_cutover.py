"""Offline, restartable cutover for related stores under one authority marker."""

from dataclasses import dataclass
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from time import time
from typing import Callable, Iterable

from backend.db.backup import backup as sqlite_backup, fsync_directory, private_candidate
from backend.db.core import Database


@dataclass(frozen=True)
class Domain:
    name: str
    requires: tuple[str, ...]
    sources: Callable[[Path], Iterable[Path]]
    ingest: Callable[[Path, Database], object]
    reset: Callable[[Database], None]
    export: Callable[[Database], dict[str, bytes]]
    sqlite_sources: frozenset[str] = frozenset()
    before_export: Callable[[Database], None] | None = None


def _hash(path: Path, *, sqlite=False):
    if sqlite:
        digest = hashlib.sha256()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.execute("BEGIN")
            for line in db.iterdump():
                digest.update(line.encode() + b"\n")
            digest.update(str(db.execute("PRAGMA user_version").fetchone()[0]).encode())
        return digest.hexdigest()
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _files(root, domain):
    files = {}
    for path in domain.sources(root):
        if path.is_file():
            if path.resolve() != path.absolute() or not path.is_relative_to(root):
                raise RuntimeError("Migration sources must be regular files inside the runtime root")
            name = path.relative_to(root).as_posix()
            files[name] = _hash(path, sqlite=name in domain.sqlite_sources)
    return files


def _write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with private_candidate(path) as temporary:
        temporary.write_bytes(data)


def _row(database, domain):
    with database.read() as db:
        return db.execute("SELECT * FROM storage_cutover WHERE domain=?", (domain.name,)).fetchone()


def _move(database, domain, state, *, generation=None, hashes=None, directory=None):
    with database.transaction() as db:
        db.execute("""INSERT INTO storage_cutover(domain,state,generation,source_hash,backup_path,updated_at)
                      VALUES(?,?,coalesce(?,1),?,?,?) ON CONFLICT(domain) DO UPDATE SET state=excluded.state,
                      generation=coalesce(?,storage_cutover.generation),source_hash=coalesce(excluded.source_hash,storage_cutover.source_hash),
                      backup_path=coalesce(excluded.backup_path,storage_cutover.backup_path),updated_at=excluded.updated_at""",
                   (domain.name, state, generation, json.dumps(hashes) if hashes is not None else None,
                    str(directory) if directory else None, time(), generation))


def import_domain(root: Path, database: Database, domain: Domain):
    with database.read() as db:
        states = dict(db.execute("SELECT domain,state FROM storage_cutover"))
    if any(states.get(dependency) != "db" for dependency in domain.requires):
        raise RuntimeError(f"Complete the dependencies of {domain.name} before importing it")
    previous = _row(database, domain)
    state = previous["state"] if previous else "legacy"
    if state == "db":
        return None
    if state == "legacy":
        generation = previous["generation"] + 1 if previous else 1
        backup = database.path.parent / f"pre-db-backup-{domain.name}-{generation}"
        files = _files(root, domain)
        backup.mkdir(mode=0o700, exist_ok=True)
        for name in files:
            if name in domain.sqlite_sources:
                with closing(sqlite3.connect((root / name).as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                    sqlite_backup(db, backup / name)
            else:
                _write(backup / name, (root / name).read_bytes())
        if _files(root, domain) != files or any(_hash(backup / name, sqlite=name in domain.sqlite_sources) != digest
                                               for name, digest in files.items()):
            raise RuntimeError(f"Legacy {domain.name} data changed during backup")
        fsync_directory(backup.parent)
        _move(database, domain, "importing", generation=generation, hashes=files, directory=backup)
        previous = _row(database, domain)
        state = previous["state"]
    files = json.loads(previous["source_hash"])
    result = None
    if state == "importing":
        backup = Path(previous["backup_path"])
        if _files(root, domain) != files or any(_hash(backup / name, sqlite=name in domain.sqlite_sources) != digest
                                               for name, digest in files.items()):
            raise RuntimeError(f"Legacy {domain.name} data or its backup changed during import")
        with database.transaction() as db:
            domain.reset(database)
            result = domain.ingest(backup, database)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError(f"Foreign key validation failed for {domain.name}")
            _move(database, domain, "imported")
        state = "imported"
    if state not in ("imported", "retiring"):
        raise RuntimeError(f"Finish exporting {domain.name} before importing it")
    _move(database, domain, "retiring")
    if set(_files(root, domain)) - set(files):
        raise RuntimeError(f"New legacy {domain.name} files appeared during retirement")
    for name, expected in files.items():
        path = root / name
        archive = path.with_name(f"{path.name}.{previous['generation']}.migrated")
        is_sqlite = name in domain.sqlite_sources
        if not path.exists() and archive.is_file() and _hash(archive, sqlite=is_sqlite) == expected:
            continue
        if not path.is_file() or _hash(path, sqlite=is_sqlite) != expected or archive.exists():
            raise RuntimeError(f"A legacy {domain.name} source changed during retirement")
        if is_sqlite:
            with closing(sqlite3.connect(path, timeout=5)) as db:
                if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise RuntimeError(f"Close other readers of the {domain.name} library before retirement")
        path.chmod(0o600)
        path.rename(archive)
        fsync_directory(path.parent)
    _move(database, domain, "db")
    return result


def export_domain(root: Path, database: Database, domain: Domain, dependent_names: tuple[str, ...]):
    with database.read() as db:
        states = dict(db.execute("SELECT domain,state FROM storage_cutover"))
    if any(states.get(name, "legacy") != "legacy" for name in dependent_names):
        raise RuntimeError(f"Roll back the dependent domains of {domain.name} first")
    previous = _row(database, domain)
    state = previous["state"] if previous else "legacy"
    if state == "legacy":
        return
    if state == "db":
        if domain.before_export is not None:
            domain.before_export(database)
        generation = previous["generation"] + 1
        stage = database.path.parent / f"pre-db-backup-{domain.name}-export-{generation}"
        _move(database, domain, "exporting", generation=generation, directory=stage)
        previous = _row(database, domain)
        state = "exporting"
    stage = Path(previous["backup_path"])
    if state == "exporting":
        output = domain.export(database)
        stage.mkdir(mode=0o700, exist_ok=True)
        for name, data in output.items():
            if not (stage / name).resolve().is_relative_to(stage):
                raise RuntimeError("An export path escaped its staging directory")
            _write(stage / name, data)
        fsync_directory(stage.parent)
        _move(database, domain, "exported", hashes={name: _hash(stage / name, sqlite=name in domain.sqlite_sources)
                                                   for name in output})
        previous = _row(database, domain)
        state = "exported"
    if state not in ("exported", "swapping"):
        raise RuntimeError(f"Finish importing {domain.name} before exporting it")
    files = json.loads(previous["source_hash"])
    legacy_files = _files(root, domain)
    if any(files.get(name) != digest for name, digest in legacy_files.items()):
        raise RuntimeError(f"The {domain.name} export conflicts with existing legacy data")
    _move(database, domain, "swapping")
    for name, digest in files.items():
        target, staged = root / name, stage / name
        if not target.resolve().is_relative_to(root):
            raise RuntimeError("An export path escaped the runtime root")
        if target.is_file() and _hash(target, sqlite=name in domain.sqlite_sources) == digest:
            continue
        if not staged.is_file() or _hash(staged, sqlite=name in domain.sqlite_sources) != digest:
            raise RuntimeError(f"Staged {domain.name} export is missing or corrupted")
        _write(target, staged.read_bytes())
    _move(database, domain, "legacy")


def resume_domains(database):
    from backend.db.accounts_domain import ACCOUNTS
    from backend.db.library_domains import PAGE_LIBRARY, PHONE_LIBRARY
    from backend.db.queue_domain import QUEUE
    from backend.db.quiesce import require_quiescent

    order = (ACCOUNTS, QUEUE, PHONE_LIBRARY, PAGE_LIBRARY)
    with database.read() as db:
        states = dict(db.execute("SELECT domain,state FROM storage_cutover WHERE state NOT IN ('db','legacy')"))
    if not any(domain.name in states for domain in order):
        return
    require_quiescent(database.path.parent, database)
    root = database.path.parent.parent
    for index in reversed(range(len(order))):
        domain = order[index]
        if states.get(domain.name) in {"exporting", "exported", "swapping"}:
            export_domain(root, database, domain, tuple(item.name for item in order[index + 1:]))
    for domain in order:
        if states.get(domain.name) in {"importing", "imported", "retiring"}:
            import_domain(root, database, domain)
