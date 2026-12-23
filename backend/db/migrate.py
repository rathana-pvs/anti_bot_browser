"""Versioned SQLite schema changes performed under the backend data-root lock."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from backend.db.backup import backup, private_candidate, validate
from backend.db.core import Database


VERSION_TABLE = "CREATE TABLE schema_versions (module TEXT PRIMARY KEY, version INTEGER NOT NULL)"
MIGRATIONS = {
    "settings": (("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",),),
    "cutover": (("""CREATE TABLE storage_cutover (
        domain TEXT PRIMARY KEY,
        state TEXT NOT NULL CHECK (state IN ('legacy','importing','imported','retiring','db',
                                            'exporting','exported','swapping')),
        generation INTEGER NOT NULL DEFAULT 0,
        source_hash TEXT,
        backup_path TEXT,
        updated_at REAL NOT NULL
    )""",),),
}


def schema_statements(filename):
    path = Path(__file__).with_name("schema") / filename
    return sql_statements(path.read_text(encoding="utf-8"))


def sql_statements(script):
    start = 0
    statements = []
    for offset, char in enumerate(script):
        if char == ";" and sqlite3.complete_statement(script[start:offset + 1]):
            statements.append(script[start:offset + 1])
            start = offset + 1
    if any(line.strip() and not line.lstrip().startswith("--") for line in script[start:].splitlines()):
        raise RuntimeError("Incomplete SQL migration")
    return tuple(statements)


def phase3_migrations():
    return {**MIGRATIONS, "accounts": (schema_statements("accounts_v1.sql"), (
        """CREATE TABLE proxy_reservations (
            profile_id TEXT PRIMARY KEY,
            proxy_id TEXT NOT NULL REFERENCES proxies(id) ON DELETE CASCADE,
            confirmed_owner TEXT REFERENCES accounts(profile_id),
            created_at REAL NOT NULL
        )""",
        """CREATE TABLE account_custom_proxies (
            profile_id TEXT PRIMARY KEY REFERENCES accounts(profile_id) ON DELETE CASCADE,
            host TEXT NOT NULL, port INTEGER NOT NULL, username TEXT, password TEXT, type TEXT NOT NULL
        )""",
    ))}


def application_migrations():
    from backend.db.library_domains import library_migrations

    return {**phase3_migrations(), "queue": (schema_statements("queue_v1.sql"), (
        "ALTER TABLE container_owners RENAME TO container_owners_v1",
        next(statement for statement in schema_statements("accounts_v1.sql") if "CREATE TABLE container_owners" in statement)
        .replace("queue_execution_id   TEXT,", "queue_execution_id   TEXT REFERENCES queue_executions(execution_id) ON DELETE SET NULL,"),
        "INSERT INTO container_owners SELECT * FROM container_owners_v1",
        "DROP TABLE container_owners_v1",
    )), "proxy_usage": (PROXY_USAGE_V1,), **library_migrations()}


# Bandwidth Webshare reports for each proxy IP, summed per hour from its activity log (proxy_usage).
PROXY_USAGE_V1 = (
    """CREATE TABLE proxy_usage_hourly (
        source_id TEXT NOT NULL, address TEXT NOT NULL, hour TEXT NOT NULL,
        bytes INTEGER NOT NULL, requests INTEGER NOT NULL, failed INTEGER NOT NULL,
        partial INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (source_id, address, hour)
    )""",
    "CREATE INDEX proxy_usage_hourly_hour ON proxy_usage_hourly(hour)",
    """CREATE TABLE proxy_usage_cursor (
        source_id TEXT PRIMARY KEY, synced_until TEXT NOT NULL, last_error TEXT, updated_at REAL NOT NULL
    )""",
)


def apply_step(db, module, version, statements):
    # Execute statements individually so SQLite's executescript cannot commit the transaction.
    for statement in statements:
        db.execute(statement)
    db.execute("INSERT INTO schema_versions VALUES (?, ?) ON CONFLICT(module) DO UPDATE SET version=excluded.version",
               (module, version))


def pending_steps(versions, migrations):
    for module, version in versions.items():
        if version > len(migrations.get(module, ())):
            raise RuntimeError(f"The database schema for {module} is newer than this build")
    for module, steps in migrations.items():
        for version, statements in enumerate(steps, 1):
            if version > versions.get(module, 0):
                yield module, version, statements


def migrate(database: Database, migrations=None) -> None:
    """Run before serving requests, after acquiring the backend's exclusive lock."""
    if migrations is None:
        migrations = MIGRATIONS
    if not database.path.exists():
        with private_candidate(database.path) as temporary:
            with closing(sqlite3.connect(temporary)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute(VERSION_TABLE)
                for step in pending_steps({}, migrations):
                    apply_step(db, *step)
                validate(db)
                db.commit()

    with closing(database.connect()) as db:
        versions = dict(db.execute("SELECT module, version FROM schema_versions"))
        pending = list(pending_steps(versions, migrations))
        if pending:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            backup(db, database.path.parent / "db-backups" / f"app-{stamp}.sqlite3")
        mode, = db.execute("PRAGMA journal_mode=WAL").fetchone()
        if mode != "wal":
            raise RuntimeError("Could not enable WAL for the application database")

    for step in pending:
        with database.transaction() as db:
            apply_step(db, *step)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Schema migration violates a foreign key")
