"""Keep existing library commit boundaries while emitting database events."""

import sqlite3

from backend.db.runtime import database_for


class LibraryConnection(sqlite3.Connection):
    def __enter__(self):
        self.changes_before = self.total_changes
        return super().__enter__()

    def __exit__(self, kind, value, traceback):
        result = super().__exit__(kind, value, traceback)
        if kind is None and self.total_changes > self.changes_before:
            self.database.notify({self.topic: ()})
        return result


def connect_library(domain, path, topic):
    database = database_for(domain, path)
    if database is None:
        return None
    connection = database.connect(factory=LibraryConnection, isolation_level="DEFERRED")
    connection.database = database
    connection.topic = topic
    return connection
