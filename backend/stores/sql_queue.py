"""Row-oriented storage with versioned snapshots for the legacy queue API."""

from collections import Counter
import json
from operator import itemgetter
from time import sleep

from backend.db.account_import import historical_account, seconds


DETAILS = ("logs", "telemetry", "preparation_telemetry")
INLINE = {"pending", "ready", "preparing", "running", "uncertain", "needs_review"}
COLUMNS = {
    "queue_metadata": ("id", "data"),
    "queue_batches": ("id", "position", "day", "data", "created_at"),
    "queue_posts": ("id", "legacy_post_id", "batch_id", "type", "position", "content", "created_at", "updated_at"),
    "queue_executions": ("execution_id", "post_id", "profile_id", "position", "status", "stage", "stage_history",
                         "scheduler_lease", "lease_owner", "lease_token", "attempt_id", "cloud_lease_token",
                         "intent_marker", "evidence", "detail", "updated_at"),
    "queue_execution_logs": ("execution_id", *DETAILS),
}


class QueueConflict(RuntimeError):
    pass


# Statuses of executions that are done and need nothing more; anything else
# (waiting, running, failed, unconfirmed, ...) is still open. Mirrors the queue
# list's SETTLED_STATUSES plus every "skipped_*" status.
SETTLED_STATUSES = ("cancelled", "completed", "published", "stopped")
# Follow-up work that can still be open on a settled execution. They mirror
# android_jobs.COMMENT_PENDING/COMMENT_RUNNING, the queue list's comment that
# needs the user, and network_recovery.ACTIVE_STATES (a test keeps them equal).
OPEN_COMMENT_STATES = ("phone_pending", "phone_commenting", "failed_input_not_found")
OPEN_RECOVERY_STATES = ("waiting_network", "confirming_network", "waiting_review", "ready", "retrying")


def _sql_list(values):
    return ",".join(f"'{value}'" for value in values)


# Batches a recent snapshot holds: any batch created since the cutoff, or with an
# execution that is open, changed since the cutoff, or has open follow-up work.
# A batch is always loaded whole, so per-batch order, start times and counts stay
# exact; the batches left out are settled history.
_RECENT_BATCHES = f"""
SELECT id FROM queue_batches WHERE created_at >= :since
UNION
SELECT p.batch_id FROM queue_executions e JOIN queue_posts p ON p.id = e.post_id
WHERE (e.status NOT IN ({_sql_list(SETTLED_STATUSES)}) AND e.status NOT LIKE 'skipped%')
   OR e.updated_at >= :since
   OR json_extract(e.detail, '$.first_comment_status') IN ({_sql_list(OPEN_COMMENT_STATES)})
   OR json_extract(e.detail, '$.comment_retry_status') = 'running'
   OR json_extract(e.detail, '$.network_recovery.state') IN ({_sql_list(OPEN_RECOVERY_STATES)})
"""


class Snapshot(dict):
    def __init__(self, content, baseline, partial=False):
        super().__init__(content)
        self.baseline = baseline
        # A partial snapshot holds only some batches (see load(recent_since=...)).
        self.partial = partial


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def details(database, execution_id):
    with database.read() as db:
        row = db.execute("SELECT logs,telemetry,preparation_telemetry FROM queue_execution_logs WHERE execution_id=?",
                         (execution_id,)).fetchone()
    return {field: json.loads(row[field]) for field in DETAILS if row is not None and row[field] is not None}


def _object(raw):
    return {} if raw == "{}" else json.loads(raw)


def _execution(row):
    (execution_id, _, account, _, status, stage, history, lease, _, _, attempt, cloud_token,
     _, _, detail, _) = row
    value = _object(detail)
    value["execution_id"] = execution_id
    value["profile_id"] = account
    value["status"] = status
    if stage is not None:
        value["stage"] = stage
    if history != "[]":
        value["stage_history"] = json.loads(history)
    if lease is not None:
        value["scheduler_lease"] = json.loads(lease)
    if attempt is not None:
        value["cloud_attempt_id"] = attempt
    if cloud_token is not None:
        value["cloud_lease_token"] = cloud_token
    return value


def load(database, recent_since=None):
    """The queue as the legacy nested dict.

    With ``recent_since`` (epoch seconds) only the batches _RECENT_BATCHES selects
    are read, so hot paths skip parsing months of finished history. Such a
    snapshot can still be saved (see save()).
    """
    cooperate = not database.in_write_transaction
    baseline = {table: {} for table in COLUMNS}
    partial = recent_since is not None
    with database.read() as db:
        cursor = db.cursor()
        cursor.row_factory = None
        where = {"queue_metadata": "", "queue_batches": "", "queue_posts": "", "queue_executions": ""}
        parameters = ()
        if partial:
            batch_ids = json.dumps([row[0] for row in cursor.execute(_RECENT_BATCHES, {"since": recent_since})])
            where = {
                "queue_metadata": "",
                "queue_batches": " WHERE id IN (SELECT value FROM json_each(?))",
                "queue_posts": " WHERE batch_id IN (SELECT value FROM json_each(?))",
                "queue_executions": " WHERE post_id IN (SELECT id FROM queue_posts WHERE batch_id IN "
                                    "(SELECT value FROM json_each(?)))",
            }
            parameters = (batch_ids,)
        for table, columns in COLUMNS.items():
            if table == "queue_execution_logs":
                continue
            sql = f"SELECT {','.join(columns)} FROM {table}{where[table]}"
            baseline[table] = {row[0]: row for row in cursor.execute(sql, parameters if where[table] else ()).fetchall()}
        cursor.execute("SELECT l.* FROM queue_execution_logs l JOIN queue_executions e USING(execution_id) "
                       "WHERE e.status IN ('pending','ready','preparing','running','uncertain','needs_review')"
                       + (" AND e.execution_id IN (SELECT value FROM json_each(?))" if partial else ""),
                       (json.dumps(list(baseline["queue_executions"])),) if partial else ())
        baseline["queue_execution_logs"] = {row[0]: row for row in cursor.fetchall()}

    root = json.loads(baseline["queue_metadata"].get(1, (1, '{"queue_version":"2.0"}'))[1])
    batches = {}
    for row in sorted(baseline["queue_batches"].values(), key=itemgetter(1)):
        payload = _object(row[3])
        payload.update(batch_id=row[0], posts=[])
        batches[row[0]] = payload
    posts = {}
    for row in _project_in_chunks(baseline["queue_posts"], position=4, cooperate=cooperate):
        payload = _object(row[5])
        payload.update(post_id=row[1], type=row[3], executions=[])
        posts[row[0]] = payload
        batches[row[2]]["posts"].append(payload)
    for values in _project_in_chunks(baseline["queue_executions"], position=3, cooperate=cooperate):
        value = _execution(values)
        log_row = baseline["queue_execution_logs"].get(values[0])
        if log_row:
            value.update({field: json.loads(raw) for field, raw in zip(DETAILS, log_row[1:]) if raw is not None})
        posts[values[1]]["executions"].append(value)
    root["daily_batches"] = list(batches.values())
    return Snapshot(root, baseline, partial)


def overview(database):
    """Every batch with its posts (no executions) in queue order, the number of
    executions per status, and (total, done) per batch, without reading execution
    details. Lets the queue list show totals while it lists only recent work."""
    with database.read() as db:
        cursor = db.cursor()
        cursor.row_factory = None
        batch_rows = cursor.execute("SELECT id, data FROM queue_batches ORDER BY position").fetchall()
        post_rows = cursor.execute("SELECT legacy_post_id, batch_id, type, content FROM queue_posts "
                                   "ORDER BY position").fetchall()
        statuses = Counter(dict(cursor.execute("SELECT status, COUNT(*) FROM queue_executions GROUP BY status")))
        counts = {batch_id: {"total": total, "done": done or 0} for batch_id, total, done in cursor.execute(
            "SELECT p.batch_id, COUNT(*), SUM(e.status IN ('published','completed')) "
            "FROM queue_executions e JOIN queue_posts p ON p.id = e.post_id GROUP BY p.batch_id")}
    batches = {}
    for batch_id, data in batch_rows:
        payload = _object(data)
        payload.update(batch_id=batch_id, posts=[])
        batches[batch_id] = payload
    for post_id, batch_id, kind, content in post_rows:
        payload = _object(content)
        payload.update(post_id=post_id, type=kind)
        batches[batch_id]["posts"].append(payload)
    return {"batches": list(batches.values()), "status_counts": statuses, "batch_counts": counts}


def _project_in_chunks(rows, *, position, cooperate):
    ordered = sorted(rows.values(), key=itemgetter(position))
    if not cooperate:
        yield from ordered
        return
    for offset in range(0, len(ordered), 128):
        if offset:
            # Projection uses Python CPU after the WAL read. Give ready writers
            # a scheduling point between chunks of a large historical queue.
            sleep(0)
        yield from ordered[offset:offset + 128]


def _id(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f"Missing {label} in legacy queue")
    return value


def _flatten(queue, baseline, keep_batch_positions=False):
    """Rows for every table. For a partial snapshot (keep_batch_positions) each
    loaded batch keeps its stored position, since batches it did not load sit
    between them; a new batch gets None, numbered by save() inside its write.
    Posts and executions are always loaded whole per batch, so their positions
    are exact either way."""
    rows = {table: {} for table in COLUMNS}
    root = dict(queue)
    batches = root.pop("daily_batches", [])
    rows["queue_metadata"][1] = (1, _json(root))
    stored_batches = baseline["queue_batches"]
    for bi, original in enumerate(batches):
        batch = dict(original)
        batch_id = _id(batch.pop("batch_id", None), "batch ID")
        if batch_id in rows["queue_batches"]:
            raise ValueError("Duplicate legacy queue batch ID")
        posts = batch.pop("posts", [])
        position = bi
        if keep_batch_positions:
            position = stored_batches[batch_id][1] if batch_id in stored_batches else None
        rows["queue_batches"][batch_id] = (batch_id, position, str(batch.get("date") or ""), _json(batch), seconds(batch.get("created_at")))
        occurrences = Counter()
        for pi, original_post in enumerate(posts):
            post = dict(original_post)
            post_id = _id(post.pop("post_id", None), "post ID")
            post_key = _json([batch_id, post_id, occurrences[post_id]])
            occurrences[post_id] += 1
            executions = post.pop("executions", [])
            kind = post.pop("type", "photo")
            rows["queue_posts"][post_key] = (post_key, post_id, batch_id, kind, pi, _json(post),
                                             seconds(post.get("created_at")), seconds(post.get("updated_at")))
            for ei, execution in enumerate(executions):
                _flatten_execution(rows, baseline, post_key, ei, execution)
    return rows


def _flatten_execution(rows, baseline, post_key, position, execution):
    data = dict(execution)
    execution_id = _id(data.pop("execution_id", None), "execution ID")
    if execution_id in rows["queue_executions"]:
        raise ValueError("Duplicate legacy queue execution ID")
    profile = _id(data.pop("profile_id", None), "execution account")
    status = data.pop("status", "pending")
    stage = data.pop("stage", None)
    history = data.pop("stage_history", [])
    scheduler = data.pop("scheduler_lease", None)
    attempt = data.pop("cloud_attempt_id", None)
    cloud_token = data.pop("cloud_lease_token", None)
    old = baseline["queue_executions"].get(execution_id)
    lease = scheduler or {}
    previous = json.loads(old[7]) if old and old[7] else {}
    token = (old[9] if old else 0) + int(previous.get("lease_id") != lease.get("lease_id"))
    old_logs = baseline["queue_execution_logs"].get(execution_id)
    if any(field in data for field in DETAILS):
        rows["queue_execution_logs"][execution_id] = (execution_id, *(
            _json(data.pop(field)) if field in data else (old_logs[index] if old_logs else None)
            for index, field in enumerate(DETAILS, 1)
        ))
        data["details_stored"] = True
    rows["queue_executions"][execution_id] = (
        execution_id, post_key, profile, position, status, stage, _encode_update(history, old[6] if old else None),
        _encode_update(scheduler, old[7] if old else None) if scheduler is not None else None,
        lease.get("owner_id"), token, attempt, cloud_token, old[12] if old else None, old[13] if old else "[]",
        _encode_update(data, old[14] if old else None),
        seconds(data.get("stage_updated_at") or data.get("updated_at")),
    )


def _encode_update(value, previous):
    encoded = _json(value)
    # SQLite's json_set preserves key order. Keep the stored bytes when only
    # the encoding differs so an untouched row remains outside the write set.
    if previous is not None and previous != encoded and _json(json.loads(previous)) == encoded:
        return previous
    return encoded


def save(database, queue, *, importing=False, confirmed_removals=frozenset()):
    """`confirmed_removals`: unresolved executions the person chose to remove after being warned they may
    already be on Facebook; only these may go while unresolved, and only unchanged since they were read."""
    from backend.services.queue_safety import is_execution_deletion_locked

    if not importing and not isinstance(queue, Snapshot):
        raise QueueConflict("Reload the SQL queue before updating it")
    baseline = queue.baseline if isinstance(queue, Snapshot) else {table: {} for table in COLUMNS}
    partial = getattr(queue, "partial", False)
    rows = _flatten(queue, baseline, keep_batch_positions=partial)
    with database.transaction() as db:
        new_batches = [key for key, row in rows["queue_batches"].items() if row[1] is None]
        if new_batches:
            # After every stored batch, including those a partial snapshot did not load.
            start = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM queue_batches").fetchone()[0]
            for offset, key in enumerate(new_batches):
                row = rows["queue_batches"][key]
                rows["queue_batches"][key] = (row[0], start + offset, *row[2:])
        for table in reversed(COLUMNS):
            if table == "queue_execution_logs":
                continue
            for key in baseline[table].keys() - rows[table].keys():
                current = _assert_current(db, table, key, baseline[table][key])
                if (table == "queue_executions" and key not in confirmed_removals
                        and is_execution_deletion_locked(_execution(current))):
                    raise QueueConflict("An active or unresolved execution cannot be removed")
                db.execute(f"DELETE FROM {table} WHERE {COLUMNS[table][0]}=?", (key,))
                database.changed("queue", str(key))
        known = {row[0] for row in db.execute("SELECT profile_id FROM accounts")} if importing else set()
        for table, columns in COLUMNS.items():
            for key, row in rows[table].items():
                old = baseline[table].get(key)
                if row == old:
                    continue
                if table == "queue_executions" and importing:
                    historical_account(db, known, row[2], "pc", Counter())
                if table == "queue_execution_logs" and old is None:
                    previous = db.execute("SELECT * FROM queue_execution_logs WHERE execution_id=?", (key,)).fetchone()
                    if previous:
                        row = tuple(current if current is not None else stored for current, stored in zip(row, previous))
                else:
                    _assert_current(db, table, key, old)
                values = ",".join("?" for _ in columns)
                updates = ",".join(f"{column}=excluded.{column}" for column in columns[1:])
                db.execute(f"INSERT INTO {table}({','.join(columns)}) VALUES ({values}) "
                           f"ON CONFLICT({columns[0]}) DO UPDATE SET {updates}", row)
                database.changed("queue", str(key))
    if isinstance(queue, Snapshot):
        queue.baseline = rows


def _assert_current(db, table, key, expected):
    columns = COLUMNS[table]
    current = db.execute(f"SELECT {','.join(columns)} FROM {table} WHERE {columns[0]}=?", (key,)).fetchone()
    if (tuple(current) if current is not None else None) != expected:
        raise QueueConflict("The queue changed before the update could be saved")
    return current


# Compare the caller's original lease in the UPDATE so revocation and each
# executor write are ordered by SQLite, including inside a larger transaction.
_LIVE_LEASE = """execution_id=? AND lease_owner IS NOT NULL
    AND status IN ('preparing','running') AND json_extract(scheduler_lease,'$.lease_id')=?"""


def persist_stage(database, execution_id, stage, timestamp, lease_id):
    if not lease_id:
        return False
    row = database.write_row(
        f"""UPDATE queue_executions SET stage=?,
              stage_history=CASE WHEN json_extract(stage_history,'$[#-1].stage')=?
                THEN stage_history ELSE json_insert(stage_history,'$[#]',json_object('stage',?,'timestamp',?)) END,
              detail=json_set(detail,'$.stage_updated_at',?), updated_at=?
            WHERE {_LIVE_LEASE} RETURNING execution_id""",
        (stage, stage, stage, timestamp, timestamp, seconds(timestamp), execution_id, lease_id),
        change=("queue", execution_id),
    )
    return row is not None


def record_evidence(database, execution_id, lease_id, profile_id, directory):
    row = database.write_row(
        f"""UPDATE queue_executions SET detail=json_set(detail,'$.evidence_dir',?),
              evidence=CASE WHEN EXISTS(SELECT 1 FROM json_each(evidence) WHERE value=?)
                THEN evidence ELSE json_insert(evidence,'$[#]',?) END
            WHERE {_LIVE_LEASE} AND profile_id=? RETURNING execution_id""",
        (directory, directory, directory, execution_id, lease_id, profile_id),
        change=("queue", execution_id),
    )
    return row is not None


def heartbeat(database, execution_id, lease_id, scheduler_config, now_ms):
    from backend.services.queue_scheduler import refresh_execution_lease

    if not lease_id:
        return None
    execution = {"scheduler_lease": {"lease_id": lease_id}}
    refresh_execution_lease(execution, lease_id, scheduler_config, now_ms)
    lease = execution["scheduler_lease"]
    row = database.write_row(
        f"""UPDATE queue_executions
            SET scheduler_lease=json_set(scheduler_lease,'$.heartbeat_at',?,'$.expires_at',?)
            WHERE {_LIVE_LEASE} RETURNING scheduler_lease""",
        (lease["heartbeat_at"], lease["expires_at"], execution_id, lease_id),
    )
    return json.loads(row[0]) if row else None
