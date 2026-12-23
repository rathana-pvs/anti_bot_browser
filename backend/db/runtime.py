"""The storage generation chosen while the backend owns its data root."""

from contextlib import contextmanager, nullcontext
from pathlib import Path

from backend.db.core import Database


_database: Database | None = None
_domains: frozenset[str] = frozenset()


@contextmanager
def bind(database: Database):
    global _database, _domains
    if _database is not None:
        raise RuntimeError("A database runtime is already bound")
    with database.read() as db:
        states = dict(db.execute("SELECT domain,state FROM storage_cutover"))
    for domain, state in states.items():
        if state not in {"db", "legacy"}:
            raise RuntimeError(f"Finish the interrupted {domain} cutover ({state}) before starting")
    _domains = frozenset(domain for domain, state in states.items() if state == "db")
    _database = database
    try:
        with database.keep_writer():
            yield
    finally:
        _database = None
        _domains = frozenset()


def database_for(domain: str, path: Path) -> Database | None:
    database = _database
    if database is None or domain not in _domains:
        return None
    return database if path.resolve().is_relative_to(database.path.parent.parent) else None


def bound() -> Database | None:
    """The app database while the backend owns its data root, for data no legacy file ever held."""
    return _database


def active_domains() -> frozenset[str]:
    return _domains


def transaction_for(domain: str, path: Path):
    database = database_for(domain, path)
    return database.transaction() if database else nullcontext()
