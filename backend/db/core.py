"""Short SQLite transactions for the process that owns the data-root lock."""

from collections import defaultdict
from contextlib import closing, contextmanager, nullcontext
import logging
from pathlib import Path
import sqlite3
import threading
from time import monotonic


logger = logging.getLogger(__name__)


class Database:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self._local = threading.local()
        self._writer_lock = threading.Lock()
        self._writer = None
        self._listeners = []
        self._listener_lock = threading.Lock()

    def connect(self, *, factory=sqlite3.Connection, isolation_level=None,
                check_same_thread=True) -> sqlite3.Connection:
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, isolation_level=isolation_level,
                             timeout=30, factory=factory, check_same_thread=check_same_thread)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def keep_writer(self):
        """Reuse the process's serialized writer while the data root is in use."""
        with self._writer_lock:
            if self._writer is not None:
                raise RuntimeError("The database writer is already active")
            self._writer = self.connect(check_same_thread=False)
        try:
            yield
        finally:
            with self._writer_lock:
                self._writer.close()
                self._writer = None

    def _write_connection(self):
        return nullcontext(self._writer) if self._writer is not None else closing(self.connect())

    @property
    def in_write_transaction(self):
        return getattr(self._local, "connection", None) is not None

    @contextmanager
    def read(self):
        active = getattr(self._local, "connection", None)
        if active is not None:
            yield active
        else:
            with closing(self.connect()) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                yield db

    def write_row(self, sql, parameters, *, change=None):
        """Execute one atomic write with RETURNING and consume it before reporting success."""
        active = getattr(self._local, "connection", None)
        if active is not None:
            rows = active.execute(sql, parameters).fetchall()
            if rows and change:
                self.changed(*change)
        else:
            with self._writer_lock, self._write_connection() as db:
                rows = db.execute(sql, parameters).fetchall()
            if rows and change:
                topic, key = change
                self.notify({topic: {key}})
        return rows[0] if rows else None

    @contextmanager
    def transaction(self):
        """Join a synchronous caller's transaction using a savepoint."""
        active = getattr(self._local, "connection", None)
        if active is not None:
            with self._savepoint(active):
                yield active
            return

        start = monotonic()
        with self._writer_lock, self._write_connection() as db:
            db.execute("BEGIN IMMEDIATE")
            acquired = monotonic()
            if acquired - start > 0.1:
                logger.warning("SQLite writer waited %.0f ms", (acquired - start) * 1000)
            self._local.connection = db
            self._local.changes = [defaultdict(set)]
            try:
                yield db
                db.commit()
                changes = self._local.changes[0]
            except BaseException:
                db.rollback()
                raise
            finally:
                del self._local.connection
                del self._local.changes
                if monotonic() - acquired > 0.05:
                    logger.warning("SQLite transaction held %.0f ms", (monotonic() - acquired) * 1000)
        if changes:
            self.notify(changes)

    def notify(self, changes) -> None:
        with self._listener_lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener({topic: frozenset(keys) for topic, keys in changes.items()})
            except Exception:
                logger.exception("SQLite change listener failed after commit")

    @contextmanager
    def _savepoint(self, db):
        changes = self._local.changes
        name = f"nested_{len(changes)}"
        db.execute(f"SAVEPOINT {name}")
        changes.append(defaultdict(set))
        try:
            yield
        except BaseException:
            db.execute(f"ROLLBACK TO {name}")
            db.execute(f"RELEASE {name}")
            raise
        else:
            db.execute(f"RELEASE {name}")
            for topic, keys in changes[-1].items():
                changes[-2][topic].update(keys)
        finally:
            changes.pop()

    def changed(self, topic: str, key: str | None = None) -> None:
        changes = getattr(self._local, "changes", None)
        if changes is None:
            raise RuntimeError("Changes must be recorded inside a transaction")
        keys = changes[-1][topic]
        if key is not None:
            keys.add(key)

    def on_change(self, listener):
        with self._listener_lock:
            self._listeners.append(listener)

        def unsubscribe():
            with self._listener_lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe
