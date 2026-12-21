"""Restore a corrupted application database without replaying publication attempts."""

from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import mkdtemp
from time import time

from backend.db.account_import import historical_account
from backend.db.backup import backup, fsync_directory, private_candidate, validate
from backend.db.core import Database
from backend.db.migrate import application_migrations, migrate
from backend.db.quiesce import require_quiescent
from backend.stores import sql_queue


RESTORE_MARKER = ".database-restore-pending"
NONTERMINAL = ("pending", "queued", "ready", "preparing", "running", "retrying")


def _worker_attempts(data_dir):
    journal = data_dir / "worker/journal.sqlite3"
    if not journal.is_file():
        return []
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return db.execute("SELECT id,token,local_id,profile_id,sequence,fingerprint FROM attempts").fetchall()


def _intents(data_dir):
    return {path.stem for folder in ("publish-intents", "worker/publish-intents")
            for path in (data_dir / folder).glob("*.json")
            if re.fullmatch(r"[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,199}", path.stem)}


def reconcile(database, data_dir):
    attempts = _worker_attempts(data_dir)
    intents = _intents(data_dir)
    with database.transaction() as db:
        state = db.execute("SELECT state FROM storage_cutover WHERE domain='queue'").fetchone()
        if state is None or state[0] != "db":
            if attempts or intents:
                raise RuntimeError("Restore a backup from the active queue database generation")
            return
        db.execute("UPDATE queue_executions SET lease_owner=NULL,scheduler_lease=NULL,lease_token=lease_token+1")
        marks = ",".join("?" for _ in NONTERMINAL)
        db.execute(f"""UPDATE queue_executions SET status='needs_review',stage='needs_review',
                    detail=json_set(detail,'$.scheduler_recovery_reason','database_restore')
                    WHERE status IN ({marks})""", NONTERMINAL)
        for execution_id in intents:
            db.execute("""UPDATE queue_executions SET status='uncertain',stage='publish_clicked',
                       intent_marker=json_object('recovered',1)
                       WHERE execution_id=? AND status NOT IN ('published','completed')""", (execution_id,))
        stamp = time()
        for attempt in attempts:
            execution_id = attempt["local_id"]
            observation = json.loads(attempt["fingerprint"] or "{}")
            receipt = json.dumps({"attempt_id": attempt["id"], "sequence": attempt["sequence"],
                                  "observation": observation})
            if db.execute("""UPDATE queue_executions SET attempt_id=?,cloud_lease_token=?,
                          detail=json_set(detail,'$.restored_worker_observation',json(?))
                          WHERE execution_id=?""",
                          (attempt["id"], attempt["token"], receipt, execution_id)).rowcount:
                continue
            profile = attempt["profile_id"]
            if not profile:
                profile = f"recovery-{execution_id}"
            if not db.execute("SELECT 1 FROM accounts WHERE profile_id=?", (profile,)).fetchone():
                historical_account(db, set(), profile, "pc", Counter())
            batch_id = f"restored-cloud:{execution_id}"
            post_id = json.dumps([batch_id, execution_id, 0], separators=(",", ":"))
            db.execute("INSERT INTO queue_batches VALUES (?,2147483647,'',?,?)",
                       (batch_id, '{"name":"Restored cloud attempt"}', stamp))
            db.execute("INSERT INTO queue_posts VALUES (?,?,?,'recovery',0,'{}',?,?)",
                       (post_id, execution_id, batch_id, stamp, stamp))
            db.execute("""INSERT INTO queue_executions(execution_id,post_id,profile_id,position,status,stage,
                       attempt_id,cloud_lease_token,detail,updated_at) VALUES(?,?,?,0,'needs_review','needs_review',?,?,?,?)""",
                       (execution_id, post_id, profile, attempt["id"], attempt["token"],
                        sql_queue._json({"scheduler_recovery_reason": "database_restore",
                                         "restored_worker_observation": json.loads(receipt)}), stamp))


def _validate_cutover_generation(database, root):
    from backend.db.accounts_domain import ACCOUNTS
    from backend.db.cutover import SETTINGS_FILES
    from backend.db.library_domains import PAGE_LIBRARY, PHONE_LIBRARY
    from backend.db.queue_domain import QUEUE

    with database.read() as db:
        states = dict(db.execute("SELECT domain,state FROM storage_cutover"))
    if any(state not in {"db", "legacy"} for state in states.values()):
        raise RuntimeError("Choose a database backup taken outside of a cutover")
    settings = [root / "data" / filename for filename in SETTINGS_FILES.values()]
    sources = {"settings": settings}
    for domain in (ACCOUNTS, QUEUE, PHONE_LIBRARY, PAGE_LIBRARY):
        sources[domain.name] = list(domain.sources(root))
    for name, paths in sources.items():
        if states.get(name) == "db":
            conflicts = any(path.is_file() for path in paths)
        else:
            conflicts = any(not path.exists() and any(path.parent.glob(f"{path.name}.*.migrated")) for path in paths)
            if name == "accounts" and any(root.glob("profiles/*/config.json.*.migrated")):
                conflicts |= not any(root.glob("profiles/*/config.json"))
        if conflicts:
            raise RuntimeError(f"The {name} backup storage generation conflicts with the current runtime")


def restore(data_dir, source):
    database = Database(data_dir / "app.sqlite3")
    marker = data_dir / RESTORE_MARKER
    source = Path(source).resolve(strict=True)
    if source == database.path:
        raise ValueError("Provide a separate SQLite backup")
    if database.path.is_file() and not marker.exists():
        try:
            with closing(sqlite3.connect(database.path.as_uri() + "?mode=ro", uri=True)) as live:
                validate(live)
        except (sqlite3.DatabaseError, RuntimeError):
            pass
        else:
            raise RuntimeError("Use a reverse cutover for a healthy database")
    work = Path(mkdtemp(prefix="db-restore-", dir=data_dir))
    candidate = Database(work / "reconciled.sqlite3")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as saved:
        backup(saved, candidate.path)
    migrate(candidate, application_migrations())
    _validate_cutover_generation(candidate, data_dir.parent)
    require_quiescent(data_dir, candidate)
    reconcile(candidate, data_dir)
    with closing(candidate.connect()) as checked:
        replacement = backup(checked, work / "verified.sqlite3")
    with private_candidate(marker) as flag:
        flag.write_text(work.name, encoding="utf-8")
    for suffix in ("", "-wal", "-shm", "-journal"):
        old = data_dir / f"app.sqlite3{suffix}"
        if old.exists():
            quarantine = work / f"original.sqlite3{suffix}"
            if suffix:
                os.replace(old, quarantine)
            else:
                shutil.copyfile(old, quarantine)
                quarantine.chmod(0o600)
                with quarantine.open("rb") as stream:
                    os.fsync(stream.fileno())
    fsync_directory(work)
    fsync_directory(data_dir)
    with private_candidate(database.path) as file:
        shutil.copyfile(replacement, file)
    marker.unlink()
    fsync_directory(data_dir)
