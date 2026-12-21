"""Settings storage enabled for the lifetime of the backend data-root lock."""

from contextlib import contextmanager
import json
import logging
from pathlib import Path

from backend.db.core import Database
from backend.db.cutover import (SETTINGS_FILES, cutover_settings, export_settings, publish_legacy_copies,
                                settings_state)
from backend.db.domain_cutover import resume_domains
from backend.db.migrate import application_migrations, migrate
from backend.db.runtime import bind


_active: Database | None = None
_keys = {filename: key for key, filename in SETTINGS_FILES.items()}
logger = logging.getLogger(__name__)


def _publish_legacy_copies(database: Database, keys=None) -> None:
    try:
        publish_legacy_copies(database, keys)
    except OSError:
        # The database already holds the value; a later save or start writes the copy again.
        logger.warning("Could not refresh the legacy settings copies for older app versions")


@contextmanager
def activate(data_dir: Path):
    from backend.db.reconcile import RESTORE_MARKER

    global _active
    if _active is not None:
        raise RuntimeError("Settings storage is already active")
    if (data_dir / RESTORE_MARKER).exists():
        raise RuntimeError("Finish the interrupted database restore before starting the backend")
    database = Database(data_dir / "app.sqlite3")
    migrate(database, application_migrations())
    state = settings_state(database)
    if state is not None and state["state"] in ("exporting", "exported", "swapping"):
        export_settings(database)
        state = settings_state(database)
    if state is None or state["state"] != "legacy":
        cutover_settings(database)
        resume_domains(database)
        _publish_legacy_copies(database)
        _active = database
    try:
        with bind(database):
            yield database
    finally:
        _active = None


def owns(path: Path) -> bool:
    return _active is not None and path.name in _keys and path.parent.resolve() == _active.path.parent


def read(path: Path) -> dict | None:
    if owns(path):
        with _active.read() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (_keys[path.name],)).fetchone()
            return json.loads(row[0]) if row is not None else None
    try:
        value = json.loads(path.read_bytes())
        if isinstance(value, dict):
            return value
    except (OSError, ValueError):
        pass
    return None


def write(path: Path, value: dict) -> bool:
    if not owns(path):
        return False
    key = _keys[path.name]
    with _active.transaction() as db:
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value)))
        _active.changed("settings", key)
    _publish_legacy_copies(_active, {key})
    return True
