"""Project staged Phase 3 rows back into the existing profile configuration shape."""

from collections import Counter
from datetime import datetime, timezone
import json

from backend.db.core import Database


def _iso(value):
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()


_CONFIG_SQL = """SELECT a.*, coalesce(p.host,c.host) AS proxy_host,coalesce(p.port,c.port) AS proxy_port,
                            coalesce(p.username,c.username) AS proxy_user,coalesce(p.password,c.password) AS proxy_pass,
                            coalesce(p.type,c.type) AS proxy_type,
                            (SELECT alias FROM device_aliases WHERE device_id=a.device_id
                             ORDER BY instr(alias,':')>0,alias LIMIT 1) AS device_serial
                            FROM accounts a LEFT JOIN proxies p ON p.id=a.proxy_id
                            LEFT JOIN account_custom_proxies c ON c.profile_id=a.profile_id
                            WHERE a.status IN ('active','on_hold','detached')"""


def read(database: Database, profile_id: str) -> dict:
    with database.read() as db:
        row = db.execute(f"{_CONFIG_SQL} AND a.profile_id=?", (profile_id,)).fetchone()
    if row is None:
        raise FileNotFoundError("Account configuration was not found")
    return _config(row)


def inventory(database: Database):
    with database.read() as db:
        rows = db.execute(f"{_CONFIG_SQL} ORDER BY a.profile_id").fetchall()
    return ((row["profile_id"], _config(row)) for row in rows)


def _config(row):
    profile = json.loads(row["extra"])
    profile.update(json.loads(row["environment"]))
    profile.update(json.loads(row["behavior"]))
    profile.update(json.loads(row["android"]))
    profile.update(id=row["profile_id"], name=row["name"], group=row["group_name"] or "",
                   created_at=_iso(row["created_at"]), updated_at=_iso(row["updated_at"]),
                   schema_version=row["schema_version"], configuration_revision=row["configuration_revision"],
                   container=json.loads(row["container"]))
    identity = profile.setdefault("account", {})
    identity.update(email=row["email"] or "", facebook_uid=row["facebook_uid"])
    if row["facebook_name"] is not None:
        identity["facebook_name"] = row["facebook_name"]
    if row["hold"] is not None:
        identity["on_hold"] = json.loads(row["hold"])
    if row["shares_identity_with"] is not None:
        identity["shares_identity_with"] = row["shares_identity_with"]
    network = profile.setdefault("network", {})
    network.update(mode=row["network_mode"], proxy_id=row["proxy_id"], proxy_type=row["proxy_type"] or "socks5",
                   proxy_host=row["proxy_host"] or "", proxy_port=row["proxy_port"],
                   proxy_user=row["proxy_user"] or "", proxy_pass=row["proxy_pass"] or "")
    if row["surface"] == "phone":
        runtime = profile.setdefault("runtime", {})
        runtime.update(kind="android_user", device_serial=row["device_serial"], android_user_id=row["android_user"],
                       android_user_serial=row["android_user_serial"], android_user_name=row["android_user_name"])
    return profile


def ids(database: Database, *, all_rows=False):
    with database.read() as db:
        where = "" if all_rows else "WHERE status IN ('active','on_hold','detached')"
        return [row[0] for row in db.execute(f"SELECT profile_id FROM accounts {where} ORDER BY profile_id")]


def exists(database: Database, profile_id: str) -> bool:
    with database.read() as db:
        return db.execute("SELECT 1 FROM accounts WHERE profile_id=? AND status IN ('active','on_hold','detached')",
                          (profile_id,)).fetchone() is not None


def write(database: Database, profile_id: str, config: dict) -> None:
    from backend.db.account_import import insert_account

    with database.transaction() as db:
        row = db.execute("SELECT status,proxy_id FROM accounts WHERE profile_id=?", (profile_id,)).fetchone()
        if row is not None and row["status"] not in ("active", "on_hold", "detached"):
            raise ValueError("This account is unavailable for writing")
        devices = dict(db.execute("SELECT alias,device_id FROM device_aliases"))
        owner = insert_account(db, profile_id, config, devices, Counter(), update=True)
        if owner and not db.execute("SELECT 1 FROM accounts WHERE profile_id=?", (owner,)).fetchone():
            raise ValueError("The shared identity owner no longer exists")
        proxy_id = (config.get("network") or {}).get("proxy_id")
        reservation = db.execute("SELECT proxy_id,confirmed_owner FROM proxy_reservations WHERE profile_id=? AND proxy_id=?",
                                 (profile_id, proxy_id)).fetchone()
        if reservation is not None and reservation["confirmed_owner"] is not None:
            if owner != reservation["confirmed_owner"] or not db.execute(
                """SELECT 1 FROM accounts a JOIN accounts owner ON owner.profile_id=?
                   WHERE a.profile_id=? AND a.surface='phone' AND a.facebook_uid=owner.facebook_uid
                   AND a.device_id<>owner.device_id AND a.proxy_id=owner.proxy_id AND a.proxy_id=?
                   AND owner.status IN ('active','on_hold')""", (owner, profile_id, reservation["proxy_id"]),
            ).fetchone():
                raise ValueError("Identity sharing requires the verified owner's proxy on another device")
        db.execute("UPDATE accounts SET shares_identity_with=? WHERE profile_id=?", (owner, profile_id))
        if reservation:
            db.execute("DELETE FROM proxy_reservations WHERE profile_id=?", (profile_id,))
        database.changed("accounts", profile_id)
        if row is not None and row["proxy_id"]:
            database.changed("proxies", row["proxy_id"])
        if proxy_id:
            database.changed("proxies", proxy_id)


def remove(database: Database, profile_id: str) -> None:
    with database.transaction() as db:
        if db.execute("UPDATE accounts SET status='deleted',proxy_id=NULL WHERE profile_id=? AND status<>'historical'",
                      (profile_id,)).rowcount:
            db.execute("DELETE FROM account_custom_proxies WHERE profile_id=?", (profile_id,))
            db.execute("DELETE FROM proxy_reservations WHERE profile_id=?", (profile_id,))
            database.changed("accounts", profile_id)
            database.changed("proxies")
