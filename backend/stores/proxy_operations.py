"""Durable receipts for provider replacements and their account moves."""

import json
from time import time


def load(database, kind, key):
    with database.read() as db:
        row = db.execute("SELECT state,outcome FROM operations WHERE id=?", (f"{kind}:{key}",)).fetchone()
    return (row["state"], json.loads(row["outcome"] or "{}")) if row else (None, {})


def open_phone_move(database, profile_id):
    with database.read() as db:
        return db.execute("""SELECT id FROM operations WHERE kind='proxy_move'
                          AND state NOT IN ('abandoned','settled')
                          AND json_extract(intent,'$.profile_id')=? LIMIT 1""", (profile_id,)).fetchone()


def unfinished(database, kind):
    with database.read() as db:
        return [(key.removeprefix(f"{kind}:"), state, json.loads(intent), json.loads(outcome or "{}"))
                for key, state, intent, outcome in db.execute(
                    "SELECT id,state,intent,outcome FROM operations WHERE kind=? AND state NOT IN ('abandoned','settled')",
                    (kind,))]


def record(database, kind, key, state, intent, outcome=None, *, start=False):
    operation_id = f"{kind}:{key}"
    timestamp = time()
    with database.transaction() as db:
        if start and db.execute("SELECT 1 FROM operations WHERE id=?", (operation_id,)).fetchone():
            return False
        db.execute("""INSERT INTO operations(id,kind,state,intent,outcome,created_at,updated_at)
                      VALUES(?,?,?,?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET state=excluded.state,
                        outcome=excluded.outcome,updated_at=excluded.updated_at
                      WHERE operations.state<>'settled'
                        AND (operations.state<>'external_done' OR excluded.state='settled')""",
                   (operation_id, kind, state, json.dumps(intent), json.dumps(outcome or {}), timestamp, timestamp))
        database.changed("operations", operation_id)
    return True
