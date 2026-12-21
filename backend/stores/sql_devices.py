"""Stable device IDs and aliases projected into the Android controller's view."""

import json


def serials(db):
    records = {}
    for row in db.execute("SELECT device_id, alias FROM device_aliases ORDER BY instr(alias, ':') > 0, alias"):
        records.setdefault(row["device_id"], []).append(row["alias"])
    return records


def device_id(db, serial):
    from backend.db.account_import import import_devices

    row = db.execute("SELECT device_id FROM device_aliases WHERE alias=?", (serial,)).fetchone()
    return row[0] if row else import_devices(db, {serial: {}})[serial]


def load(database):
    with database.read() as db:
        aliases = serials(db)
        devices = {}
        for row in db.execute("SELECT * FROM devices WHERE kind='phone' AND merged_into IS NULL"):
            names = aliases.get(row["id"])
            if not names:
                continue
            data = json.loads(row["settings"])
            data.update(serial=names[0], aliases=names)
            if row["label"] is not None:
                data["label"] = row["label"]
            for key in ("first_seen", "last_seen"):
                if row[key] and key not in data:
                    from backend.stores.sql_accounts import _iso
                    data[key] = _iso(row[key])
            devices[names[0]] = data
    return {"devices": devices}


def save(database, devices):
    from backend.db.account_import import seconds

    with database.transaction() as db:
        lookup = dict(db.execute("SELECT alias,device_id FROM device_aliases"))
        device_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        for serial, original in devices.items():
            record = original.copy()
            aliases = {serial, *record.pop("aliases", [])}
            matches = {lookup[alias] for alias in aliases if alias in lookup}
            primary = lookup.get(serial) or next(iter(sorted(matches)), None) or device_id(db, serial)
            for other in sorted(matches - {primary}):
                db.execute("UPDATE devices SET merged_into=? WHERE id=?", (primary, other))
                db.execute("UPDATE accounts SET device_id=? WHERE device_id=?", (primary, other))
                db.execute("UPDATE phone_reservations SET device_id=? WHERE device_id=?", (primary, other))
                for table in ("backups", "observations", "restores"):
                    if table in device_tables:
                        db.execute(f"UPDATE {table} SET device_id=? WHERE device_id=?", (primary, other))
                db.execute("UPDATE device_aliases SET device_id=? WHERE device_id=?", (primary, other))
                lookup = {key: primary if value == other else value for key, value in lookup.items()}
            first = seconds(record.pop("first_seen", None))
            last = seconds(record.pop("last_seen", None))
            db.execute("UPDATE devices SET label=?,settings=?,first_seen=?,last_seen=? WHERE id=?",
                       (record.pop("label", None), json.dumps(record), first, last, primary))
            db.executemany("INSERT INTO device_aliases VALUES (?,?,?,?) ON CONFLICT(alias) DO UPDATE SET "
                           "device_id=excluded.device_id,last_seen=excluded.last_seen",
                           [(alias, primary, first, last) for alias in sorted(aliases)])
            lookup.update({alias: primary for alias in aliases})
            database.changed("devices", primary)
