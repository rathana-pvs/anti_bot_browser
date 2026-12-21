"""Persist the existing container state machine in the accounts database."""

from time import time
from backend.db.runtime import active_domains


def load(database):
    with database.read() as db:
        records = {}
        for row in db.execute("SELECT profile_id,operation_id AS execution_id,state,token,manager_id,backend_pid,"
                              "backend_start_time,used,heartbeat_expires_at,hard_deadline_at,cleanup_started_at,"
                              "cleanup_error FROM container_owners"):
            value = {key: row[key] for key in row.keys() if key != "profile_id" and row[key] is not None}
            value["used"] = bool(value["used"])
            records[row["profile_id"]] = value
        return records


def save(database, owners):
    from backend.db.account_import import historical_account

    with database.transaction() as db:
        existing = load(database)
        for profile_id in existing.keys() - owners.keys():
            db.execute("DELETE FROM container_owners WHERE profile_id=?", (profile_id,))
            database.changed("container_owners", profile_id)
        known = {row[0] for row in db.execute("SELECT profile_id FROM accounts")}
        for profile_id, owner in owners.items():
            if existing.get(profile_id) == owner:
                continue
            historical_account(db, known, profile_id, "pc", {"historical_accounts": 0})
            operation = owner.get("execution_id") or owner["token"]
            kind = next((name for prefix, name in (("manual:", "manual"), ("live:", "live"),
                                                   ("profile_export_", "export")) if operation.startswith(prefix)), "legacy")
            queue_id = None
            if "queue" in active_domains() and db.execute("SELECT 1 FROM queue_executions WHERE execution_id=?", (operation,)).fetchone():
                queue_id, kind = operation, "queue"
            db.execute("""INSERT INTO container_owners (profile_id,state,token,operation_id,operation_kind,queue_execution_id,manager_id,
                          backend_pid,backend_start_time,used,heartbeat_expires_at,hard_deadline_at,cleanup_started_at,
                          cleanup_error,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(profile_id) DO UPDATE SET state=excluded.state,token=excluded.token,
                          operation_id=excluded.operation_id,operation_kind=excluded.operation_kind,
                          queue_execution_id=excluded.queue_execution_id,
                          manager_id=excluded.manager_id,backend_pid=excluded.backend_pid,
                          backend_start_time=excluded.backend_start_time,used=excluded.used,
                          heartbeat_expires_at=excluded.heartbeat_expires_at,hard_deadline_at=excluded.hard_deadline_at,
                          cleanup_started_at=excluded.cleanup_started_at,cleanup_error=excluded.cleanup_error,
                          updated_at=excluded.updated_at""",
                       (profile_id, owner["state"], owner["token"], operation, kind, queue_id, owner["manager_id"],
                        owner.get("backend_pid"), owner.get("backend_start_time"), int(bool(owner.get("used"))),
                        owner["heartbeat_expires_at"], owner["hard_deadline_at"], owner.get("cleanup_started_at"),
                        owner.get("cleanup_error"), time()))
            database.changed("container_owners", profile_id)
