"""Read-only inventory and drift report for legacy storage."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from automation.engine.runtime_paths import runtime_root


JSON_STORES = (
    "data/posting_queue.json", "data/posting_queue.json.bak", "data/manager_settings.json",
    "data/android_devices.json", "data/container_owners.json", "data/pc_identity.json",
    "data/phone_manager.json", "data/profile_groups.json", "data/phone_reservations.json",
    "data/maintenance_jobs.json", "proxies/proxy_pool.json", "proxies/proxy_settings.json",
    "proxies/proxy_sources.json", "proxies/proxy_source_keys.json", "data/webshare.json",
)
JSON_COLLECTIONS = (
    "profiles/*/config.json", "data/queue_details/*.json", "data/queue_archive/*.json",
    "data/worker/publish-intents/*.json",
)
SQLITE_STORES = (
    "data/phone_manager/backups/library.sqlite3", "data/page_manager/pages.sqlite3",
    "data/reel_creator/creator.sqlite3", "data/website_connections/websites.sqlite3",
    "data/api-idempotency.sqlite3", "data/worker/journal.sqlite3",
)
RULES = {
    "proxy_membership": "Proxy holder list and account proxy ID disagree",
    "proxy_details": "Account proxy connection and pool disagree",
    "proxy_missing": "Account refers to a proxy missing from the pool",
    "proxy_limit": "Proxy exceeds its configured holder limit",
    "proxy_endpoint": "Pool contains duplicate proxy endpoints",
    "phone_alias": "Phone alias appears under multiple device records",
    "phone_missing": "Phone account refers to an unregistered device",
    "phone_uid": "Multiple linked accounts have the same UID on one phone",
    "phone_user": "Multiple linked accounts claim one Android user",
    "phone_detached": "Detached account has a cleared Android user",
    "account_reference": "Queue execution, restore or container owner names a missing account",
    "execution_id": "Queue execution has a missing or duplicate ID",
    "backup_reference": "Backup identity or folder reference is missing",
    "account_id": "Profile configuration has a duplicate account ID",
    "invalid_record": "A record has an unexpected shape or missing key",
}


def read_json(path):
    try:
        return json.loads(path.read_bytes()), "readable"
    except FileNotFoundError:
        return None, "absent"
    except (OSError, ValueError):
        return None, "unreadable"


def records(value, findings):
    if not isinstance(value, list):
        findings["invalid_record"] += 1
        return []
    findings["invalid_record"] += sum(not isinstance(item, dict) for item in value)
    return [item for item in value if isinstance(item, dict)]


def mapping(value):
    return value if isinstance(value, dict) else {}


def identifier(value):
    return value if isinstance(value, str) and value.strip() else None


def check_accounts(accounts, devices, findings):
    # Associate aliases transitively, including aliases linking two legacy keys.
    parents = {}
    claimed_aliases = set()

    def canonical(serial):
        while serial in parents and parents[serial] != serial:
            serial = parents[serial]
        return serial

    for serial, record in devices.items():
        aliases = mapping(record).get("aliases", [])
        aliases = {serial, *(alias for alias in aliases if identifier(alias))} if isinstance(aliases, list) else {serial}
        for alias in aliases:
            findings["phone_alias"] += alias in claimed_aliases
            parents[canonical(alias)] = canonical(serial)
        claimed_aliases.update(aliases)

    users, uids = set(), set()
    for account in accounts.values():
        runtime = mapping(account.get("runtime"))
        if runtime.get("kind") != "android_user":
            continue
        serial = identifier(runtime.get("device_serial"))
        if serial not in parents:
            findings["phone_missing"] += 1
        if runtime.get("detached") and runtime.get("android_user_id") is None:
            findings["phone_detached"] += 1
            continue
        user = runtime.get("android_user_id")
        uid = identifier(mapping(account.get("account")).get("facebook_uid"))
        if serial is None or type(user) is not int:
            findings["invalid_record"] += 1
            continue
        device = canonical(serial)
        for key, seen, value in (("phone_user", users, user), ("phone_uid", uids, uid)):
            if value is not None:
                findings[key] += (device, value) in seen
                seen.add((device, value))


def check_proxies(accounts, pool, settings, source_settings, findings):
    by_id, endpoints = {}, set()
    for proxy in records(pool, findings):
        proxy_id = identifier(proxy.get("id"))
        if proxy_id is None or proxy_id in by_id:
            findings["invalid_record"] += 1
            continue
        by_id[proxy_id] = proxy
        endpoint = tuple(str(proxy.get(field) or "") for field in ("host", "port", "username"))
        findings["proxy_endpoint"] += endpoint in endpoints
        endpoints.add(endpoint)

    memberships = defaultdict(set)
    for profile_id, account in accounts.items():
        network = mapping(account.get("network"))
        proxy_id = identifier(network.get("proxy_id"))
        if proxy_id is None:
            continue
        memberships[proxy_id].add(profile_id)
        proxy = by_id.get(proxy_id)
        if proxy is None:
            findings["proxy_missing"] += 1
            continue
        fields = {"host": "host", "port": "port", "user": "username", "pass": "password", "type": "type"}
        findings["proxy_details"] += any(
            str(network.get(f"proxy_{field}") or "") != str(proxy.get(column) or "")
            for field, column in fields.items()
        )

    cap = settings.get("accounts_per_proxy")
    cap = cap if type(cap) is int and 1 <= cap <= 20 else 1
    for proxy_id, proxy in by_id.items():
        saved = proxy.get("profile_ids")
        if not isinstance(saved, list):
            saved = [proxy.get("profile_id")]
        holders = {member for member in saved if identifier(member)}
        findings["proxy_membership"] += len(holders ^ memberships[proxy_id])
        source = source_settings.get(proxy.get("source_id") if identifier(proxy.get("source_id")) else "default",
                                     source_settings.get("default", {}))
        limit = source.get("accounts_per_proxy")
        limit = limit if type(limit) is int and 1 <= limit <= 20 else cap
        findings["proxy_limit"] += len(memberships[proxy_id]) > limit


def check_queue(queue, accounts, findings):
    seen = set()
    for batch in records(queue.get("daily_batches", []), findings):
        for post in records(batch.get("posts", []), findings):
            for execution in records(post.get("executions", []), findings):
                execution_id = identifier(execution.get("execution_id"))
                findings["execution_id"] += execution_id is None or execution_id in seen
                seen.add(execution_id)
                if identifier(execution.get("profile_id")) not in accounts:
                    findings["account_reference"] += 1
                    findings["missing_queue_account"] += 1
                    findings["missing_active_queue_account"] += execution.get("status") in (
                        "pending", "ready", "preparing", "running", "uncertain", "needs_review",
                    )


def sqlite_summary(path, checks):
    if not path.is_file():
        return "absent"
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            with db:
                db.execute("BEGIN")
                version, = db.execute("PRAGMA user_version").fetchone()
                count, = db.execute("SELECT count(*) FROM sqlite_schema WHERE type = 'table'").fetchone()
                checks(db)
        return f"readable, schema version {version}, {count} tables"
    except (OSError, sqlite3.Error):
        return "unreadable"


def check_library(db, accounts, findings):
    tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if "backups" in tables:
        columns = {column[1] for column in db.execute("PRAGMA table_info(backups)")}
        for column, table, key in (("identity_uid", "identities", "uid"), ("folder_id", "backup_folders", "id")):
            if column in columns and table in tables:
                count, = db.execute(f"SELECT count(*) FROM backups b WHERE b.{column} IS NOT NULL "
                                    f"AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.{key}=b.{column})").fetchone()
                findings["backup_reference"] += count
    for table, column in (("restores", "detached_profile_id"), ("page_restores", "profile_id")):
        if table in tables:
            missing = sum(
                profile_id not in accounts
                for profile_id, in db.execute(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL")
            )
            findings["account_reference"] += missing
            findings["missing_restore_account"] += missing


def benchmark(root):
    # Only copy inputs the measured operations use. This excludes databases, browser data and backups.
    with TemporaryDirectory(prefix="automat-db-baseline-") as temporary:
        scratch = Path(temporary)
        inputs = [root / name for name in JSON_STORES[:2]]
        for pattern in ("profiles/*/config.json", "data/queue_details/*.json",
                        "proxies/proxy_pool.json", "data/manager_settings.json"):
            inputs.extend(root.glob(pattern))
        for source in inputs:
            if source.is_file():
                destination = scratch / source.relative_to(root)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
        try:
            result = subprocess.run([sys.executable, "-m", "backend.db.legacy_benchmark", "--scratch-runtime"],
                                    env={**os.environ, "AUTOMAT_FB_ROOT": temporary},
                                    capture_output=True, text=True, timeout=60, check=True,
                                    cwd=Path(__file__).resolve().parents[2])
            return json.loads(result.stdout.splitlines()[-1])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return {}


def build_report(root, *, measure=True):
    findings = Counter()
    sources = {}
    inventory = []
    for name in JSON_STORES:
        sources[name], status = read_json(root / name)
        inventory.append((name, status))

    accounts = {}
    for pattern in JSON_COLLECTIONS:
        counts = Counter()
        for path in sorted(root.glob(pattern)):
            value, status = read_json(path)
            counts[status] += 1
            if pattern == JSON_COLLECTIONS[0] and status == "readable":
                if not isinstance(value, dict):
                    findings["invalid_record"] += 1
                    continue
                profile_id = identifier(value.get("id")) or path.parent.name
                findings["account_id"] += profile_id in accounts
                accounts.setdefault(profile_id, value)
        inventory.append((pattern, f"{counts['readable']} readable, {counts['unreadable']} unreadable"))

    def get(name):
        return mapping(sources[name])

    check_accounts(accounts, mapping(get("data/android_devices.json").get("devices")), findings)
    proxy_sources = {row["id"]: row for row in records(get("proxies/proxy_sources.json").get("sources", []), findings)
                     if identifier(row.get("id"))}
    check_proxies(accounts, sources["proxies/proxy_pool.json"] or [], get("proxies/proxy_settings.json"),
                  proxy_sources, findings)
    check_queue(get("data/posting_queue.json"), accounts, findings)
    findings["missing_owner_account"] = sum(profile_id not in accounts for profile_id in get("data/container_owners.json"))
    findings["account_reference"] += findings["missing_owner_account"]

    for index, name in enumerate(SQLITE_STORES):
        check = (lambda db: check_library(db, accounts, findings)) if index < 2 else lambda db: None
        inventory.append((name, sqlite_summary(root / name, check)))
    hybrid_root = (identifier(get("data/phone_manager.json").get("hybrid_data_dir")) or os.getenv("HPM_DATA_DIR")
                   or str(Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "hybrid-phone-manager"))
    hybrid = Path(hybrid_root).expanduser() / ".runtime/backup-library/library.sqlite3"
    inventory.append(("Hybrid library (external)", sqlite_summary(hybrid, lambda db: None)))
    inventory.append(("data/backend-service.lock", "present" if (root / "data/backend-service.lock").exists() else "absent"))
    inventory.append(("data/container_owners.lock", "present" if (root / "data/container_owners.lock").exists() else "absent"))

    report = ["# Database migration dry run", "", "Counts only. Account identifiers and source values are omitted.",
              "Unreadable sources require review. This online scan can observe concurrent changes.",
              "", "## Inventory", "", "| Store | Status |", "|---|---|"]
    report.extend(f"| `{name}` | {status} |" for name, status in inventory)
    report.extend(["", "## Drift", "", "| Check | Count |", "|---|---:|"])
    report.extend(f"| {description} | {findings[key]} |" for key, description in RULES.items())
    report.extend(["", "### Missing account references by source", "",
                   f"- Queue executions: {findings['missing_queue_account']} "
                   f"({findings['missing_active_queue_account']} pending, in flight or unresolved).",
                   f"- Restore records: {findings['missing_restore_account']}.",
                   f"- Container owners: {findings['missing_owner_account']}."])
    timings = benchmark(root) if measure else {}
    report.extend(["", "## Legacy performance baseline", ""])
    if timings:
        report.append(f"Temporary copy, median of five runs. Queue save {timings['queue_ms']:.2f} ms, "
                      f"account listing {timings['profiles_ms']:.2f} ms (Docker calls stubbed).")
    else:
        report.append("Baseline unavailable." if measure else "Baseline skipped.")
    return "\n".join(report) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", required=True, help="write the redacted report only")
    parser.parse_args()
    root = runtime_root()
    path = root / "data/db-migration-report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = build_report(root)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".db-migration-report-", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(report)
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    print("Wrote data/db-migration-report.md")


if __name__ == "__main__":
    main()
