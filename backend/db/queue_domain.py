"""Stage the queue and its detail sidecars in the application database."""

import json
from contextlib import closing
import sqlite3

from backend.db.account_import import read_source
from backend.db.domain_cutover import Domain
from backend.stores import sql_queue


def sources(root):
    yield root / "data/posting_queue.json"
    yield root / "data/posting_queue.json.bak"
    yield from (root / "data/queue_details").glob("*.json")


def ingest(root, database):
    path = root / "data/posting_queue.json"
    queue = read_source(path if path.is_file() else path.with_suffix(".json.bak"), {"queue_version": "2.0", "daily_batches": []})
    history = {path.stem: read_source(path, {}) for path in (root / "data/queue_details").glob("*.json")}
    with database.read() as db:
        known = {row[0] for row in db.execute("SELECT profile_id FROM accounts WHERE status IN ('active','on_hold','detached')")}
    journal = database.path.parent / "worker/journal.sqlite3"
    cloud_tokens = {}
    if journal.is_file():
        with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as worker:
            cloud_tokens = dict(worker.execute("SELECT id, token FROM attempts"))
    for batch in queue["daily_batches"]:
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                stored = history.get(execution.get("execution_id"), {})
                for key in sql_queue.DETAILS:
                    if key in stored and key not in execution:
                        execution[key] = stored[key]
                attempt = execution.get("cloud_attempt_id")
                if attempt in cloud_tokens:
                    execution["cloud_lease_token"] = cloud_tokens[attempt]
                if execution.get("profile_id") not in known and execution.get("status") in ("queued", "pending", "preparing", "running", "ready"):
                    execution.update(status="needs_review", stage="needs_review", scheduler_lease=None,
                                     error="Account missing during queue cutover")
    sql_queue.save(database, queue, importing=True)
    with database.transaction() as db:
        db.execute("UPDATE container_owners SET queue_execution_id=operation_id, operation_kind='queue' "
                   "WHERE operation_id IN (SELECT execution_id FROM queue_executions)")


def reset(database):
    with database.transaction() as db:
        db.execute("UPDATE container_owners SET queue_execution_id=NULL")
        for table in reversed(sql_queue.COLUMNS):
            db.execute(f"DELETE FROM {table}")


def export(database):
    queue = sql_queue.load(database)
    output = {"data/posting_queue.json": json.dumps(queue, indent=2).encode()}
    with database.read() as db:
        for execution_id, *fields in db.execute("SELECT * FROM queue_execution_logs"):
            if "/" in execution_id or "\\" in execution_id or execution_id.startswith("."):
                raise ValueError("Unsafe legacy execution detail filename")
            detail = {key: json.loads(value) for key, value in zip(sql_queue.DETAILS, fields) if value is not None}
            output[f"data/queue_details/{execution_id}.json"] = json.dumps({"execution_id": execution_id, **detail}).encode()
    return output


QUEUE = Domain("queue", ("accounts",), sources, ingest, reset, export)
