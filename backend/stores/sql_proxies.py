"""Pool projection and provisional assignments for the accounts generation."""

import json
from time import time


def load(database):
    with database.read() as db:
        members = {}
        for row in db.execute("SELECT proxy_id, profile_id FROM proxy_members "
                              "UNION SELECT proxy_id, profile_id FROM proxy_reservations ORDER BY profile_id"):
            members.setdefault(row[0], []).append(row[1])
        pool = []
        for row in db.execute("SELECT * FROM proxies ORDER BY rowid"):
            ids = members.get(row["id"], [])
            value = {**json.loads(row["extra"]), **json.loads(row["geo"]), **json.loads(row["health"])}
            value.update({key: row[key] for key in ("id", "type", "host", "port", "username", "password",
                                                   "source_id", "created_at", "updated_at")})
            for key in ("central_name", "lease_id", "lease_ended", "held_by_phone", "replaced_by"):
                if row[key]:
                    value[key] = row[key]
            if row["group_name"] is not None:
                value["group"] = row["group_name"]
            if row["status"] != "active":
                value["status"] = row["status"]
            value.update(profile_ids=ids, profile_id=ids[0] if ids else None, assigned=bool(ids))
            pool.append(value)
    return pool


def save(database, pool):
    from backend.db.account_import import insert_proxy

    with database.transaction() as db:
        current = {proxy["id"]: proxy for proxy in load(database)}
        incoming = {proxy["id"]: proxy for proxy in pool}
        for proxy_id in current.keys() - incoming.keys():
            if db.execute("SELECT 1 FROM proxy_members WHERE proxy_id=? UNION ALL "
                          "SELECT 1 FROM proxy_reservations WHERE proxy_id=?", (proxy_id, proxy_id)).fetchone():
                raise ValueError("Assigned proxies cannot be removed")
            db.execute("UPDATE proxies SET replaced_by=NULL WHERE replaced_by=?", (proxy_id,))
            db.execute("DELETE FROM proxies WHERE id=?", (proxy_id,))
            database.changed("proxies", proxy_id)
        changed = {key: proxy for key, proxy in incoming.items() if current.get(key) != proxy}
        for proxy in changed.values():
            insert_proxy(db, proxy, update=True)
        for proxy_id, proxy in changed.items():
            replacement = proxy.get("replaced_by")
            db.execute("UPDATE proxies SET replaced_by=? WHERE id=?", (replacement if replacement in incoming else None, proxy_id))
            database.changed("proxies", proxy_id)


def reserve(database, profile_id, proxy_id, limit, *, beside=None):
    with database.transaction() as db:
        if not db.execute("SELECT 1 FROM proxies WHERE id=?", (proxy_id,)).fetchone():
            raise ValueError("Selected proxy does not exist")
        holders = {row[0] for row in db.execute("SELECT profile_id FROM proxy_members WHERE proxy_id=? "
                                              "UNION SELECT profile_id FROM proxy_reservations WHERE proxy_id=?",
                                              (proxy_id, proxy_id))}
        if profile_id not in holders and beside not in holders and len(holders) >= limit:
            raise ValueError("The proxy reached its account limit")
        db.execute("""INSERT INTO proxy_reservations VALUES (?,?,?,?) ON CONFLICT(profile_id) DO UPDATE SET
                      proxy_id=excluded.proxy_id,confirmed_owner=excluded.confirmed_owner,created_at=excluded.created_at""",
                   (profile_id, proxy_id, beside, time()))
        database.changed("proxies", proxy_id)


def held(database, profile_id):
    with database.read() as db:
        row = db.execute("SELECT proxy_id FROM proxy_reservations WHERE profile_id=? UNION ALL "
                         "SELECT proxy_id FROM accounts WHERE profile_id=? AND proxy_id IS NOT NULL LIMIT 1",
                         (profile_id, profile_id)).fetchone()
    return row[0] if row else None


def release(database, profile_id):
    with database.transaction() as db:
        removed = db.execute("DELETE FROM proxy_reservations WHERE profile_id=?", (profile_id,)).rowcount
        if not removed:
            removed = db.execute("UPDATE accounts SET proxy_id=NULL WHERE profile_id=? AND proxy_id IS NOT NULL",
                                 (profile_id,)).rowcount
        if removed:
            database.changed("accounts", profile_id)
            database.changed("proxies")
    return bool(removed)


def restore(database, profile_id, proxy_id):
    with database.transaction() as db:
        db.execute("DELETE FROM proxy_reservations WHERE profile_id=?", (profile_id,))
        db.execute("UPDATE accounts SET proxy_id=? WHERE profile_id=?", (proxy_id, profile_id))
        database.changed("accounts", profile_id)
        database.changed("proxies")
