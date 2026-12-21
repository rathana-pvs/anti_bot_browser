from contextlib import closing
import sqlite3

import pytest

from backend.db.backup import backup
from backend.db.core import Database
from backend.db.migrate import MIGRATIONS, migrate


@pytest.fixture
def database(tmp_path):
    database = Database(tmp_path / "app.sqlite3")
    migrate(database)
    return database


def test_database_bootstraps_private_wal_file(database):
    with database.read() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("INSERT INTO settings VALUES ('key', '{}')")
    assert database.path.stat().st_mode & 0o777 == 0o600


def test_nested_rollback_discards_inner_write_and_event(database):
    events = []
    database.on_change(events.append)

    def broken_listener(_):
        raise ValueError("listener failure")

    database.on_change(broken_listener)
    database.on_change(events.append)
    with database.transaction() as db:
        db.execute("INSERT INTO settings VALUES ('outer', '{}')")
        database.changed("settings", "outer")
        with pytest.raises(ValueError):
            with database.transaction() as inner:
                inner.execute("INSERT INTO settings VALUES ('failed', '{}')")
                database.changed("settings", "failed")
                raise ValueError("abort nested write")
        with database.transaction() as inner:
            inner.execute("INSERT INTO settings VALUES ('nested', '{}')")
            database.changed("settings", "nested")
        assert events == []

    with database.read() as db:
        assert [row[0] for row in db.execute("SELECT key FROM settings ORDER BY key")] == ["nested", "outer"]
    assert events == [{"settings": {"outer", "nested"}}] * 2


def test_outer_rollback_discards_successful_savepoint_and_event(database):
    events = []
    database.on_change(events.append)
    with pytest.raises(ValueError):
        with database.transaction():
            with database.transaction() as db:
                db.execute("INSERT INTO settings VALUES ('nested', '{}')")
                database.changed("settings", "nested")
            raise ValueError("abort outer write")
    with database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0
    assert events == []


def test_single_statement_obeys_transaction_and_reports_only_committed_rows(database):
    events = []
    database.on_change(events.append)
    insert = "INSERT INTO settings VALUES (?, '{}') RETURNING key"
    with database.keep_writer():
        with pytest.raises(ValueError), database.transaction():
            assert database.write_row(insert, ("rolled-back",), change=("settings", "rolled-back"))[0] == "rolled-back"
            assert not events
            raise ValueError("abort")
        with database.read() as db:
            assert not db.execute("SELECT key FROM settings").fetchone()
        assert database.write_row(insert, ("committed",), change=("settings", "committed"))[0] == "committed"
        with database.read() as db:
            assert db.execute("SELECT key FROM settings").fetchone()[0] == "committed"
    assert events == [{"settings": {"committed"}}]


def test_backup_includes_uncheckpointed_wal_commit(database, tmp_path):
    destination = tmp_path / "db-backups/app-backup.sqlite3"
    with closing(database.connect()) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO settings VALUES ('from_wal', '{}')")
        assert database.path.with_name(database.path.name + "-wal").stat().st_size > 0
        backup(writer, destination)
        with closing(sqlite3.connect(destination)) as copy:
            assert copy.execute("SELECT key FROM settings").fetchone()[0] == "from_wal"
            assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert destination.stat().st_mode & 0o777 == 0o600


def test_pending_migration_backs_up_and_rolls_back_failed_step(database):
    changes = {**MIGRATIONS, "failed": (("CREATE TABLE partial (id INT)", "BAD SQL"),)}
    with pytest.raises(sqlite3.OperationalError):
        migrate(database, changes)
    assert len(list((database.path.parent / "db-backups").glob("*.sqlite3"))) == 1
    with database.read() as db:
        assert db.execute("SELECT name FROM sqlite_schema WHERE name='partial'").fetchone() is None
        assert db.execute("SELECT module FROM schema_versions WHERE module='failed'").fetchone() is None


def test_refuses_newer_schema(database):
    updated = {**MIGRATIONS, "settings": (*MIGRATIONS["settings"], ("CREATE TABLE future (id INT)",))}
    migrate(database, updated)
    with pytest.raises(RuntimeError, match="newer than this build"):
        migrate(database)
