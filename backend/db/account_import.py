"""Normalize the legacy accounts domain into a staged Phase 3 database."""

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from backend.db.core import Database
from backend.stores import accounts as account_store


def read_source(path: Path, default):
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return default
    if not isinstance(value, type(default)):
        raise ValueError(f"Unexpected legacy format in {path.name}")
    return value


def seconds(value):
    if type(value) in (int, float):
        return value
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return 0


def nonempty(value):
    return value if isinstance(value, str) and value.strip() else None


def split(mapping, *names):
    return {name: mapping.pop(name) for name in names if name in mapping}


def import_devices(db, legacy_devices):
    aliases = {}
    groups = {}
    for serial, record in legacy_devices.items():
        known = {serial, *(alias for alias in record.get("aliases", []) if nonempty(alias))}
        matched = {aliases[alias] for alias in known if alias in aliases}
        for key in sorted(matched):
            known.update(groups.pop(key))
        # Prefer persisted hardware serials over wireless endpoints when records overlap.
        canonical = min(matched | {serial}, key=lambda value: (":" in value, value))
        groups[canonical] = known
        aliases.update({alias: canonical for alias in known})
    device_ids = {}
    for canonical, names in groups.items():
        record = legacy_devices[canonical].copy()
        record.pop("aliases", None)
        device_id = f"phone-{uuid5(NAMESPACE_URL, 'local-phone/' + canonical)}"
        first = seconds(record.pop("first_seen", None))
        last = seconds(record.pop("last_seen", None))
        db.execute("INSERT INTO devices(id,kind,label,settings,first_seen,last_seen) VALUES (?,'phone',?,?,?,?)",
                   (device_id, record.pop("label", None), json.dumps(record), first, last))
        db.executemany("INSERT INTO device_aliases VALUES (?,?,?,?)",
                       [(alias, device_id, first, last) for alias in sorted(names)])
        device_ids.update({alias: device_id for alias in names})
    return device_ids


def insert_proxy(db, original, *, recovered=False, update=False):
    record = original.copy()
    proxy_id = record.pop("id")
    endpoint = split(record, "type", "host", "port", "username", "password")
    source = split(record, "source_id", "lease_id", "lease_ended", "central_name", "held_by_phone", "group")
    geo = split(record, "country", "country_code", "region", "city", "timezone", "geo_source",
                "geo_checked_at", "geo_last_error", "exit_ip")
    health = split(record, "latency_ms", "reachable", "last_checked", "quality")
    split(record, "assigned", "profile_id", "profile_ids")
    replacement = record.pop("replaced_by", None)
    created = seconds(record.pop("created_at", None))
    updated = seconds(record.pop("updated_at", None))
    retired = record.pop("status", None) == "retired" or bool(replacement)
    endpoint_host = nonempty(endpoint.get("host"))
    endpoint_port = endpoint.get("port")
    if endpoint_host is None or not str(endpoint_port).isdigit() or not 1 <= int(endpoint_port) <= 65535:
        raise ValueError("A proxy needs a valid host and port before cutover")
    upsert = """ ON CONFLICT(id) DO UPDATE SET type=excluded.type, host=excluded.host, port=excluded.port,
               username=excluded.username, password=excluded.password, source_id=excluded.source_id,
               lease_id=excluded.lease_id, lease_ended=excluded.lease_ended, central_name=excluded.central_name,
               held_by_phone=excluded.held_by_phone, geo=excluded.geo, health=excluded.health,
               group_name=excluded.group_name, extra=excluded.extra, status=excluded.status, updated_at=excluded.updated_at"""
    db.execute("""INSERT INTO proxies (id,type,host,port,username,password,source_id,lease_id,lease_ended,
                  central_name,held_by_phone,geo,health,group_name,extra,status,created_at,updated_at)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""" + (upsert if update else ""),
               (proxy_id, endpoint.get("type") or "socks5", endpoint_host, int(endpoint_port),
                endpoint.get("username") or "", endpoint.get("password") or "",
                "recovered" if recovered else source.get("source_id"), source.get("lease_id"), source.get("lease_ended"),
                source.get("central_name"), int(bool(source.get("held_by_phone"))),
                json.dumps(geo), json.dumps(health), source.get("group"), json.dumps(record),
                "retired" if retired else "active", created, updated))
    return replacement


def insert_account(db, profile_id, original, devices, findings, *, update=False):
    config = original.copy()
    split(config, "id")
    values = split(config, "name", "created_at", "updated_at", "schema_version", "configuration_revision", "group")
    identity = (config.pop("account", None) or {}).copy()
    runtime = (config.pop("runtime", None) or {}).copy()
    network = (config.pop("network", None) or {}).copy()
    phone = runtime.get("kind") == "android_user"
    detached = phone and bool(runtime.get("detached"))
    device_id = "pc"
    if phone:
        serial = nonempty(runtime.pop("device_serial", None))
        if serial is None:
            raise ValueError("A phone account is missing its device serial")
        if serial not in devices:
            devices.update(import_devices(db, {serial: {}}))
            findings["recovered_devices"] += 1
        device_id = devices[serial]
    binding = split(runtime, "android_user_id", "android_user_serial", "android_user_name")
    normalized = split(identity, "facebook_uid", "facebook_name", "email", "on_hold", "shares_identity_with")
    uid = nonempty(normalized.get("facebook_uid"))
    status = "detached" if detached else "on_hold" if normalized.get("on_hold") else "active"
    user = None if detached else binding.get("android_user_id")
    review = None
    if phone and not detached:
        if user is None:
            review = "missing Android user binding"
        elif db.execute("SELECT 1 FROM accounts WHERE device_id=? AND status IN ('active','on_hold') "
                        "AND profile_id<>? AND (android_user=? OR facebook_uid=?)", (device_id, profile_id, user, uid)).fetchone():
            review = "duplicate Android user binding or Facebook UID"
        if review:
            if update:
                raise ValueError(review)
            status = "review"
            findings["review_accounts"] += 1
    proxy_id = nonempty(network.pop("proxy_id", None))
    mode = network.pop("mode", "proxy")
    copied = split(network, "proxy_host", "proxy_port", "proxy_user", "proxy_pass", "proxy_type")
    if proxy_id and not db.execute("SELECT 1 FROM proxies WHERE id=?", (proxy_id,)).fetchone():
        if update:
            raise ValueError("The selected proxy no longer exists")
        insert_proxy(db, {"id": proxy_id, "host": copied.get("proxy_host"), "port": copied.get("proxy_port"),
                          "username": copied.get("proxy_user"), "password": copied.get("proxy_pass"),
                          "type": copied.get("proxy_type")}, recovered=True)
        findings["recovered_proxies"] += 1
    custom = not proxy_id and bool(copied.get("proxy_host")) and mode == "custom"
    if not proxy_id and copied.get("proxy_host") and not custom:
        # Legacy custom proxy configurations have no pool ID. Retain them until an operator can
        # decide whether to register that endpoint without changing the profile's connection.
        network.update(copied)
        if not update:
            status = "review"
        review = "custom proxy connection has no pool ID"
        findings["custom_proxy_accounts"] += 1
    environment = split(config, "requested_environment", "effective_environment", "observed_environment",
                        "resources", "effective_resources", "fingerprint", "restart_required")
    behavior = split(config, "behavior_mode", "behavior_seed", "automation")
    android = split(config, "android_setup", "android_network", "android_privacy", "android_details_pending")
    if runtime:
        android["runtime"] = runtime
    container = config.pop("container", None) or {}
    config.update(account=identity, network=network)
    upsert = """ ON CONFLICT(profile_id) DO UPDATE SET name=excluded.name, surface=excluded.surface,
                  device_id=excluded.device_id, android_user=excluded.android_user,
                  android_user_serial=excluded.android_user_serial,android_user_name=excluded.android_user_name,
                  facebook_uid=excluded.facebook_uid,facebook_name=excluded.facebook_name,email=excluded.email,
                  proxy_id=excluded.proxy_id,network_mode=excluded.network_mode,group_name=excluded.group_name,
                  status=excluded.status,review_reason=excluded.review_reason,hold=excluded.hold,
                  container=excluded.container,environment=excluded.environment,behavior=excluded.behavior,
                  android=excluded.android,extra=excluded.extra,schema_version=excluded.schema_version,
                  configuration_revision=excluded.configuration_revision,updated_at=excluded.updated_at"""
    db.execute("""INSERT INTO accounts (profile_id,name,surface,device_id,android_user,android_user_serial,
                  android_user_name,facebook_uid,facebook_name,email,proxy_id,network_mode,group_name,status,
                  review_reason,hold,container,environment,behavior,android,extra,source_snapshot,schema_version,
                  configuration_revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
               + (upsert if update else ""),
               (profile_id, values.get("name") or profile_id, "phone" if phone else "pc", device_id,
                user, None if detached else binding.get("android_user_serial"), binding.get("android_user_name"), uid,
                normalized.get("facebook_name"), normalized.get("email"), proxy_id, mode, values.get("group"), status, review,
                json.dumps(normalized["on_hold"]) if "on_hold" in normalized else None, json.dumps(container),
                json.dumps(environment), json.dumps(behavior), json.dumps(android), json.dumps(config),
                json.dumps(original) if review else None, int(values.get("schema_version") or 1),
                int(values.get("configuration_revision") or 0), seconds(values.get("created_at")), seconds(values.get("updated_at"))))
    db.execute("DELETE FROM account_custom_proxies WHERE profile_id=?", (profile_id,))
    if custom:
        db.execute("INSERT INTO account_custom_proxies VALUES (?,?,?,?,?,?)",
                   (profile_id, copied["proxy_host"], int(copied["proxy_port"]), copied.get("proxy_user"),
                    copied.get("proxy_pass"), copied.get("proxy_type") or "socks5"))
    return nonempty(normalized.get("shares_identity_with"))


def historical_account(db, known, profile_id, device_id, findings):
    if profile_id is None or profile_id in known:
        return
    db.execute("INSERT INTO accounts (profile_id,name,surface,device_id,status,schema_version,created_at,updated_at) "
               "VALUES (?,?,?,?,'historical',1,0,0)",
               (profile_id, profile_id, "pc" if device_id == "pc" else "phone", device_id))
    known.add(profile_id)
    findings["historical_accounts"] += 1


def import_ownership(db, root, devices, profile_ids, findings):
    owners = read_source(root / "data/container_owners.json", {})
    for profile_id, owner in owners.items():
        historical_account(db, profile_ids, profile_id, "pc", findings)
        operation = owner["execution_id"]
        if operation.startswith("live:"):
            kind = "live"
        elif operation.startswith("manual:"):
            kind = "manual"
        elif operation.startswith("profile_export_"):
            kind = "export"
        else:
            # The queue cutover checks whether this operation actually names a queue row.
            kind = "legacy"
        db.execute("""INSERT INTO container_owners (profile_id,state,token,operation_id,operation_kind,manager_id,
                      backend_pid,backend_start_time,used,heartbeat_expires_at,hard_deadline_at,cleanup_started_at,
                      cleanup_error,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (profile_id, owner["state"], owner["token"], operation, kind, owner["manager_id"],
                    owner.get("backend_pid"), owner.get("backend_start_time"), int(bool(owner.get("used"))),
                    owner["heartbeat_expires_at"], owner["hard_deadline_at"], owner.get("cleanup_started_at"),
                    owner.get("cleanup_error"), owner.get("cleanup_started_at") or 0))

    reservations = read_source(root / "data/phone_reservations.json", {}).get("reservations", [])
    for record in reservations:
        serial = record["phone"]
        if serial not in devices:
            devices.update(import_devices(db, {serial: {}}))
            findings["recovered_devices"] += 1
        device = devices[serial]
        profile_id = nonempty(record.get("profile_id"))
        historical_account(db, profile_ids, profile_id, device, findings)
        acquired = seconds(record.get("acquired_at"))
        interrupted = seconds(record["interrupted_at"]) if record.get("interrupted_at") else None
        db.execute("""INSERT INTO phone_reservations (device_id,holder,profile_id,recovery,state,run_id,interrupted_at,
                      attempt_id,process_pid,process_started,acquired_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (device, record["holder"], profile_id, record["recovery"], record["state"], record.get("run_id"),
                    interrupted, record.get("attempt_id"), record.get("pid"), record.get("pid_started"), acquired,
                    interrupted if interrupted is not None else acquired))

    jobs = read_source(root / "data/maintenance_jobs.json", {}).get("jobs", [])
    for job in jobs:
        state = {"succeeded": "settled", "failed": "settled", "interrupted": "needs_review"}.get(job["state"])
        if state is None:
            if job["state"] != "running":
                raise ValueError("Unrecognized legacy maintenance job state")
            state = "external_running" if job.get("worker_pid") else "intent"
        created = seconds(job["created_at"])
        recent = seconds(job.get("ended_at") or job.get("started_at")) or created
        payload = job.copy()
        outcome = split(payload, "result", "error", "ended_at") if job["state"] != "running" else {}
        payload["legacy_state"] = payload.pop("state")
        db.execute("INSERT INTO operations (id,kind,state,intent,outcome,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                   (job["id"], f"{job['module']}_{job['operation']}", state, json.dumps(payload),
                    json.dumps(outcome) if outcome else None, created, recent))
    findings.update({"owners": len(owners), "reservations": len(reservations), "maintenance_jobs": len(jobs)})


def stage_accounts(root: Path, database: Database) -> dict:
    """Import the accounts domain into an empty Stage 3 fixture database."""
    findings = Counter()
    configs = [(directory.name, account_store.read(directory)) for directory in account_store.directories(root / "profiles")]
    configs.sort(key=lambda pair: (seconds(pair[1].get("created_at")), pair[0]))
    pool = read_source(root / "proxies/proxy_pool.json", [])
    devices_data = read_source(root / "data/android_devices.json", {}).get("devices", {})
    with database.transaction() as db:
        devices = import_devices(db, devices_data)
        replacements = {proxy["id"]: insert_proxy(db, proxy) for proxy in pool}
        for key, filename in (("proxy_sources", "proxy_sources.json"), ("proxy_settings", "proxy_settings.json")):
            db.execute("INSERT INTO settings VALUES (?,?)", (key, json.dumps(read_source(root / "proxies" / filename, {}))))
        for proxy_id, replacement in replacements.items():
            if replacement in replacements:
                db.execute("UPDATE proxies SET replaced_by=? WHERE id=?", (replacement, proxy_id))
            elif replacement:
                findings["missing_replacements"] += 1
        links = {}
        for directory, profile in configs:
            profile_id = nonempty(profile.get("id")) or directory
            links[profile_id] = insert_account(db, profile_id, profile, devices, findings)
        for profile_id, owner in links.items():
            if owner in links:
                db.execute("UPDATE accounts SET shares_identity_with=? WHERE profile_id=?", (owner, profile_id))
            elif owner:
                findings["missing_identity_owners"] += 1
        import_ownership(db, root, devices, set(links), findings)
        findings["accounts"] = len(configs)
        findings["proxies"] = db.execute("SELECT count(*) FROM proxies").fetchone()[0]
    return dict(findings)
