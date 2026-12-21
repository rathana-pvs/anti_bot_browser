"""SQLite-aware backups and durable publication of new database files."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from tempfile import mkstemp


def fsync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def private_candidate(destination: Path):
    fd, name = mkstemp(prefix=f"{destination.name}.new-", dir=destination.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        temporary.replace(destination)
        fsync_directory(destination.parent)
    finally:
        temporary.unlink(missing_ok=True)


def validate(db: sqlite3.Connection) -> None:
    integrity = db.execute("PRAGMA integrity_check").fetchall()
    if [row[0] for row in integrity] != ["ok"] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("SQLite candidate failed integrity or foreign key verification")


def backup(db: sqlite3.Connection, destination: Path) -> Path:
    """Take a consistent backup, including committed frames in the source WAL."""
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with private_candidate(destination) as temporary:
        with closing(sqlite3.connect(temporary)) as copy:
            db.backup(copy)
            mode, = copy.execute("PRAGMA journal_mode=DELETE").fetchone()
            if mode != "delete":
                raise RuntimeError("Could not make the SQLite backup self-contained")
            validate(copy)
    fsync_directory(destination.parent.parent)
    return destination
