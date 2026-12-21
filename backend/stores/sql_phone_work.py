"""Durable phone reservations and maintenance records in the accounts generation."""

import json

from backend.db.account_import import historical_account, seconds, split
from backend.stores.sql_accounts import _iso
from backend.stores.sql_devices import device_id, serials


def reservations(database):
    with database.read() as db:
        aliases = serials(db)
        return {aliases[row["device_id"]][0]: {
            "phone": aliases[row["device_id"]][0], "holder": row["holder"], "profile_id": row["profile_id"],
            "recovery": row["recovery"], "state": row["state"], "run_id": row["run_id"],
            "interrupted_at": _iso(row["interrupted_at"]) if row["interrupted_at"] is not None else None,
            "attempt_id": row["attempt_id"], "pid": row["process_pid"], "pid_started": row["process_started"],
            "acquired_at": _iso(row["acquired_at"]),
        } for row in db.execute("SELECT * FROM phone_reservations")}


def save_reservations(database, records):
    with database.transaction() as db:
        assigned = {}
        known = {row[0] for row in db.execute("SELECT profile_id FROM accounts")}
        for serial, record in records.items():
            device = device_id(db, serial)
            if device in assigned:
                raise RuntimeError("Multiple reservations refer to the same phone")
            assigned[device] = record
        for key, in db.execute("SELECT device_id FROM phone_reservations").fetchall():
            if key not in assigned:
                db.execute("DELETE FROM phone_reservations WHERE device_id=?", (key,))
                database.changed("reservations", key)
        for key, record in assigned.items():
            profile_id = record.get("profile_id")
            historical_account(db, known, profile_id, key, {"historical_accounts": 0})
            acquired = seconds(record["acquired_at"])
            interrupted = seconds(record["interrupted_at"]) if record.get("interrupted_at") else None
            db.execute("""INSERT INTO phone_reservations (device_id,holder,profile_id,recovery,state,run_id,interrupted_at,
                          attempt_id,process_pid,process_started,acquired_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(device_id) DO UPDATE SET holder=excluded.holder,profile_id=excluded.profile_id,
                          recovery=excluded.recovery,state=excluded.state,run_id=excluded.run_id,interrupted_at=excluded.interrupted_at,
                          attempt_id=excluded.attempt_id,process_pid=excluded.process_pid,process_started=excluded.process_started,
                          acquired_at=excluded.acquired_at,updated_at=excluded.updated_at""",
                       (key, record["holder"], profile_id, record["recovery"], record["state"], record.get("run_id"),
                        interrupted, record.get("attempt_id"), record.get("pid"), record.get("pid_started"), acquired,
                        interrupted if interrupted is not None else acquired))
            database.changed("reservations", key)


def jobs(database):
    with database.read() as db:
        result = {}
        for job_id, intent, outcome in db.execute("SELECT id,intent,outcome FROM operations "
                                                  "WHERE json_type(intent,'$.legacy_state') IS NOT NULL"):
            value = json.loads(intent)
            value["state"] = value.pop("legacy_state")
            if outcome:
                value.update(json.loads(outcome))
            result[job_id] = value
        return result


def save_jobs(database, records):
    with database.transaction() as db:
        existing = jobs(database)
        for job_id in existing.keys() - records.keys():
            db.execute("DELETE FROM operations WHERE id=?", (job_id,))
            database.changed("operations", job_id)
        for job_id, job in records.items():
            if existing.get(job_id) == job:
                continue
            payload = job.copy()
            legacy_state = payload["legacy_state"] = payload.pop("state")
            if legacy_state == "running":
                state = "external_running" if job.get("worker_pid") else "intent"
                outcome = {}
            else:
                state = "needs_review" if legacy_state == "interrupted" else "settled"
                outcome = split(payload, "result", "error", "ended_at")
            db.execute("""INSERT INTO operations(id,kind,state,intent,outcome,created_at,updated_at) VALUES(?,?,?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET state=excluded.state,intent=excluded.intent,
                          outcome=excluded.outcome,updated_at=excluded.updated_at""",
                       (job_id, f"{job['module']}_{job['operation']}", state, json.dumps(payload),
                        json.dumps(outcome) if outcome else None, seconds(job["created_at"]),
                        seconds(job.get("ended_at") or job.get("started_at") or job["created_at"])))
            database.changed("operations", job_id)
