"""Copy and switch the accounts, pool, devices and ownership as one domain."""

import json

from backend.db.account_import import stage_accounts
from backend.db.domain_cutover import Domain
from backend.stores import sql_accounts, sql_devices, sql_ownership, sql_phone_work, sql_proxies


DOCUMENTS = (
    "proxies/proxy_settings.json", "proxies/proxy_sources.json", "proxies/proxy_source_keys.json",
    "data/webshare.json", "data/profile_groups.json",
)
STORES = (
    "proxies/proxy_pool.json", "data/android_devices.json", "data/container_owners.json",
    "data/phone_reservations.json", "data/maintenance_jobs.json", *DOCUMENTS,
)


def sources(root):
    yield from (root / name for name in STORES)
    yield from root.glob("profiles/*/config.json")


def ingest(root, database):
    from backend.db.account_import import read_source

    result = stage_accounts(root, database)
    with database.transaction() as db:
        for name in DOCUMENTS:
            path = root / name
            if path.is_file():
                db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           (path.stem, json.dumps(read_source(path, {}))))
    return result


def reset(database):
    with database.transaction() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        # Reverse cutovers retain their previous rows until this prerequisite is imported again.
        for table in ("container_owners", "page_restores", "page_followers", "page_admins", "pages", "identity_imports", "observations",
                      "restores", "backups", "backup_folders", "identities", "queue_execution_logs", "queue_executions",
                      "queue_posts", "queue_batches", "queue_metadata"):
            if table in tables:
                db.execute(f"DELETE FROM {table}")
        for table in ("proxy_reservations", "account_custom_proxies", "phone_reservations", "operations",
                      "container_owners", "accounts", "device_aliases", "proxies"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM devices WHERE id<>'pc'")
        db.executemany("DELETE FROM settings WHERE key=?", [(name.rsplit("/", 1)[1][:-5],) for name in DOCUMENTS])


def before_export(database):
    with database.read() as db:
        pending = db.execute("SELECT 1 FROM operations WHERE kind IN ('proxy_move','webshare_replace') "
                             "AND state NOT IN ('settled','abandoned') LIMIT 1").fetchone()
    if pending:
        raise RuntimeError("Resolve interrupted proxy operations before rolling accounts back")


def export(database):
    values = {
        "proxies/proxy_pool.json": sql_proxies.load(database),
        "data/android_devices.json": sql_devices.load(database),
        "data/container_owners.json": sql_ownership.load(database),
        "data/phone_reservations.json": {"version": 1, "reservations": list(sql_phone_work.reservations(database).values())},
        "data/maintenance_jobs.json": {"version": 1, "jobs": list(sql_phone_work.jobs(database).values())},
    }
    with database.read() as db:
        for name in DOCUMENTS:
            key = name.rsplit("/", 1)[1][:-5]
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if row:
                values[name] = json.loads(row[0])
        for profile_id, snapshot in db.execute("SELECT profile_id,source_snapshot FROM accounts WHERE status='review'"):
            if snapshot:
                values[f"profiles/{profile_id}/config.json"] = json.loads(snapshot)
    for profile_id in sql_accounts.ids(database):
        values[f"profiles/{profile_id}/config.json"] = sql_accounts.read(database, profile_id)
    return {name: json.dumps(value, indent=2).encode() for name, value in values.items()}


ACCOUNTS = Domain("accounts", ("settings",), sources, ingest, reset, export, before_export=before_export)
