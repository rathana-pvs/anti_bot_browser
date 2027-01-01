"""Pages as the person sees them: each Page with its admins and where each admin is right now.

An admin is an identity (UID). Its place is worked out from the accounts and backups every time
the Pages are read, never stored:
- live: an active account is this identity, and it is not on hold or needing attention;
- held: the account is on hold;
- attention: the account's health needs attention (logged out, checkpoint, refused actions);
- backup_only: no active account, but a backup of this identity is in a library;
- missing: neither.

An account also has a working Page (`account.page_id` in its config): the Page it is switched into
and posts as. An account working as a Page is listed under it even while its UID is not known yet.

Warming visits read which Page an account shows (`record_reading`). An account with no working
Page is linked to it, and a Page not known yet is added. An account that shows another Page than
its working Page keeps its settings: the difference is shown, and the person decides.
"""
from __future__ import annotations

import difflib
import time
from datetime import datetime
from typing import Any

from backend.modules.page_manager import library
from backend.modules.page_manager.library import PageError
from backend.services import android_devices, facebook_page
from backend.services.profile_service import creation_lock
from backend.stores import accounts as account_store

MIN_LIVE_ADMINS = 2
# An admin whose account is live but no visit has seen working as the Page for longer than this may
# have been removed from the Page on Facebook.
NOT_SEEN_DAYS = 7


def _configs() -> list[dict[str, Any]]:
    root = android_devices.PROFILES_DIR
    configs = []
    # One read for every account instead of one per account.
    for profile_dir, config in sorted(account_store.inventory(root), key=lambda item: item[0]):
        if isinstance(config, dict):
            config.setdefault("id", profile_dir.name)
            configs.append(config)
    return configs


def _health() -> dict[str, dict]:
    try:
        from backend.services.account_health import current_health
        return current_health()
    except Exception as error:  # health is advice; Pages still list without it
        print(f"[Page Manager] Could not read account health: {error}")
        return {}


def _backups() -> dict[str, dict[str, Any]]:
    """Per UID: how many backups the two libraries hold for it, and the newest one's date."""
    found: dict[str, dict[str, Any]] = {}

    def add(uid: str | None, when: Any, source: str) -> None:
        if not uid:
            return
        entry = found.setdefault(uid, {"count": 0, "latest": None, "sources": []})
        entry["count"] += 1
        if source not in entry["sources"]:
            entry["sources"].append(source)
        stamp = _timestamp(when)
        if stamp is not None and (entry["latest"] is None or stamp > entry["latest"]):
            entry["latest"] = stamp
    try:
        from backend.modules.phone_manager import library as phone_library
        for backup in phone_library.listing():
            add(backup.get("identity_uid"), backup.get("created"), "phone_manager")
    except Exception as error:
        print(f"[Page Manager] Could not read Phone Manager backups: {error}")
    try:
        from backend.modules.phone_manager import hybrid_library
        if hybrid_library.status().get("available"):
            for backup in hybrid_library.listing()["backups"]:
                add(backup.get("account_uid"), backup.get("uploaded"), "hybrid")
    except Exception as error:
        print(f"[Page Manager] Could not read Hybrid backups: {error}")
    return found


def _timestamp(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _phone_history() -> dict[str, set[str]]:
    try:
        from backend.modules.phone_manager import library as phone_library
        return phone_library.phones_by_identity()
    except Exception as error:
        print(f"[Page Manager] Could not read Phone Manager history: {error}")
        return {}


def _connected_phones() -> set[str]:
    """Phones ADB sees right now. Nothing on the phone is changed."""
    try:
        return {android_devices.canonical_serial(device["serial"]) for device in android_devices._client().devices()
                if device.get("state") == "device"}
    except Exception:
        return set()


def _identity_names() -> dict[str, str]:
    try:
        from backend.modules.phone_manager import library as phone_library
        return {row["uid"]: row["name"] for row in phone_library.identities() if row.get("name")}
    except Exception:
        return {}


def _saved_logins() -> dict[str, dict[str, bool]]:
    """Per UID: whether Phone Manager holds a password and a 2FA secret for it (never the values)."""
    try:
        from backend.modules.phone_manager import library as phone_library
        return {row["uid"]: {"password": row["has_password"], "two_factor": row["has_2fa"]}
                for row in phone_library.identities() if row.get("has_password") or row.get("has_2fa")}
    except Exception:
        return {}


def _where(config: dict, devices: dict) -> dict[str, Any]:
    runtime = config.get("runtime") or {}
    if runtime.get("kind") == android_devices.ANDROID_RUNTIME:
        serial = android_devices.canonical_serial(runtime.get("device_serial") or "")
        label = (devices.get(serial) or {}).get("label") or serial
        user = runtime.get("android_user_name") or f"user {runtime.get('android_user_id')}"
        return {"surface": "phone", "label": f"{label} · {user}", "phone": serial,
                "android_user_id": runtime.get("android_user_id")}
    return {"surface": "pc", "label": "PC"}


def _account(config: dict, devices: dict, health: dict) -> dict[str, Any]:
    account = config.get("account") or {}
    uid = account.get("facebook_uid")
    hold = account.get("on_hold") if isinstance(account.get("on_hold"), dict) else None
    detached = bool(android_devices.detached_reason(config.get("runtime")))
    stage = (health.get(config["id"]) or {}).get("stage")
    if detached:
        state = None
    elif stage == "attention":
        state = "attention"  # a checkpoint shows even while held; hold_note still says it is held
    elif hold and hold.get("since"):
        state = "held"
    else:
        state = "live"
    reading = facebook_page.load(config["id"])
    seen = (reading or {}).get("page_id")
    working = account.get("page_id") if isinstance(account.get("page_id"), str) else None
    return {"profile_id": config["id"], "name": config.get("name") or config["id"],
            "uid": uid if isinstance(uid, str) and library.ID_RE.fullmatch(uid) else None,
            "page_id": working, "state": state, "stage": stage, "hold_note": (hold or {}).get("note"),
            "where": _where(config, devices), "reading": reading,
            # The Page the last visit saw, when it is not the working Page.
            "shows_other_page": seen if seen and working and seen != working else None,
            "proxy_id": (config.get("network") or {}).get("proxy_id") or None}


def accounts() -> list[dict[str, Any]]:
    """Every active (not detached) account, with its UID, working Page, state and where it is."""
    devices = android_devices.load_store().get("devices", {})
    health = _health()
    return [entry for entry in (_account(config, devices, health) for config in _configs())
            if entry["state"] is not None]


def _admin_sources(page_id: str, rows: list[dict], active: list[dict], by_uid: dict[str, dict]):
    """A Page's admins as (uid, admin row or None, active account or None): every listed admin, then
    every active account working as the Page that no listed admin already is."""
    listed_uids: set[str] = set()
    listed_profiles: set[str] = set()
    for row in rows:
        account = by_uid.get(row["uid"])
        listed_uids.add(row["uid"])
        if account:
            listed_profiles.add(account["profile_id"])
        yield row["uid"], row, account
    for account in active:
        if account["page_id"] == page_id and account["profile_id"] not in listed_profiles:
            if account["uid"] and account["uid"] in listed_uids:
                continue
            yield account["uid"], None, account


def admin_counts() -> dict[str, dict[str, int]]:
    """Per Page ID: its live admins and all its (not removed) admins, counted as `overview` does.
    Nothing is settled or read from backups, so other pages can show it cheaply."""
    active = accounts()
    by_uid = {entry["uid"]: entry for entry in active if entry["uid"]}
    counts = {}
    for page in library.pages():
        current = [account for _, row, account in _admin_sources(page["page_id"], page["admin_rows"], active, by_uid)
                   if not (row or {}).get("removed_at")]
        counts[page["page_id"]] = {"live": sum(bool(account) and account["state"] == "live" for account in current),
                                   "total": len(current)}
    return counts


def overview() -> dict[str, Any]:
    """Every Page with its admins, and what could become Pages: accounts that read a Page name but
    have no working Page yet, grouped by that name. Names are not IDs, so nothing is merged here."""
    from backend.modules.page_manager import restore
    try:
        restore.settle()
    except Exception as error:  # a restore that can't be settled now is tried again on the next read
        print(f"[Page Manager] Could not settle restores: {error}")
    restores = restore.latest_by_admin()
    active = accounts()
    now = time.time()
    by_uid = {entry["uid"]: entry for entry in active if entry["uid"]}
    backups = _backups()
    names = _identity_names()
    logins = _saved_logins()
    result = []
    for page in library.pages():
        admins = [{**_admin(uid, row, account, backups.get(uid or ""), names), "saved_login": logins.get(uid or "")}
                  for uid, row, account in _admin_sources(page["page_id"], page.pop("admin_rows"), active, by_uid)]
        # Only readings of this Page: an account may have shown another Page on its last visit.
        readings = [a["account"]["reading"] for a in admins if a["account"] and a["account"]["reading"]
                    and a["account"]["reading"].get("page_id") in (None, page["page_id"])]
        page.update(_followers(page, readings))
        _name_from_readings(page, readings)
        for admin in admins:
            record = restores.get((page["page_id"], admin["uid"] or ""))
            admin["restore"] = record and {key: record[key] for key in (
                "job_id", "state", "message", "profile_id", "account_name", "created", "settled")}
        live = sum(admin["state"] == "live" for admin in admins if not admin["removed_at"])
        page.update(admins=admins, live_admins=live,
                    admin_count=sum(not admin["removed_at"] for admin in admins),
                    at_risk=page["status"] == library.ACTIVE and live < MIN_LIVE_ADMINS)
        page["health"] = health(page, now)
        result.append(page)
    return {"pages": result, "suggestions": _suggestions(active, result),
            "min_live_admins": MIN_LIVE_ADMINS, "not_seen_days": NOT_SEEN_DAYS}


def _proxies() -> dict[str, dict]:
    try:
        from backend.services.proxy_service import pool_by_id
        return pool_by_id()
    except Exception:
        return {}


def health(page: dict, now: float) -> dict[str, Any]:
    """What could lose this Page, worst first: {level: ok|warning|danger, issues: [{code, level, text}]}.

    - no live admin, or fewer than MIN_LIVE_ADMINS;
    - every live admin behind one proxy, or on one phone: one failure takes them all down;
    - a live admin no visit has seen working as the Page for NOT_SEEN_DAYS: maybe removed on Facebook.
    An archived Page is not checked."""
    issues: list[dict[str, str]] = []
    if page["status"] != library.ACTIVE:
        return {"level": "ok", "issues": issues}

    def add(code: str, level: str, text: str) -> None:
        issues.append({"code": code, "level": level, "text": text})
    current = [admin for admin in page["admins"] if not admin["removed_at"]]
    live = [admin for admin in current if admin["state"] == "live" and admin["account"]]
    if not live:
        add("no_live_admin", "danger", "No admin is live: posting and recovery depend on accounts that are "
                                       "on hold, need attention, or exist only in backups.")
    elif len(live) < MIN_LIVE_ADMINS:
        add("few_live_admins", "warning", f"Only {len(live)} admin is live. Keep at least {MIN_LIVE_ADMINS}, "
                                          "so losing one account does not lose the Page.")
    if len(live) >= 2:
        proxies = {admin["account"]["proxy_id"] for admin in live}
        if len(proxies) == 1 and None not in proxies:
            proxy = _proxies().get(next(iter(proxies))) or {}
            label = f" ({proxy['host']})" if proxy.get("host") else ""
            add("same_proxy", "warning", f"Every live admin uses the same proxy{label}. If it fails or is "
                                         "flagged, all of them are affected.")
        phones = {admin["account"]["where"].get("phone") for admin in live}
        if len(phones) == 1 and None not in phones:
            add("same_phone", "warning", f"Every live admin is on the same phone "
                                         f"({live[0]['account']['where']['label'].split(' · ')[0]}).")
    stale = [admin for admin in live if admin["last_seen"] and now - admin["last_seen"] > NOT_SEEN_DAYS * 86400]
    if stale:
        names = ", ".join(admin["name"] or admin["uid"] or "?" for admin in stale)
        add("not_seen", "warning", f"Not seen working as this Page for over {NOT_SEEN_DAYS} days: {names}. "
                                   "Check that they are still admins on Facebook.")
    level = "danger" if any(issue["level"] == "danger" for issue in issues) else "warning" if issues else "ok"
    return {"level": level, "issues": issues}


def _admin(uid: str | None, row: dict | None, account: dict | None, backups: dict | None,
           names: dict[str, str]) -> dict[str, Any]:
    if account:
        state = account["state"]
    elif backups:
        state = "backup_only"
    else:
        state = "missing"
    return {"uid": uid, "name": (account or {}).get("name") or names.get(uid or "") or None,
            "source": (row or {}).get("source", library.ACCOUNT),
            "listed": row is not None, "first_seen": (row or {}).get("first_seen"),
            "last_seen": (row or {}).get("last_seen"), "removed_at": (row or {}).get("removed_at"),
            "state": state, "account": account, "backups": backups or {"count": 0, "latest": None, "sources": []}}


def _followers(page: dict, readings: list[dict]) -> dict[str, Any]:
    """The newest follower count: the Page's own, or what its accounts' visits read later."""
    best = {"followers": page.get("followers"), "followers_seen_at": page.get("followers_seen_at")}
    for reading in readings:
        seen = reading.get("followers_seen_at") or reading.get("seen_at")
        if isinstance(reading.get("followers"), int) and (best["followers_seen_at"] is None
                                                          or (seen and seen > best["followers_seen_at"])):
            best = {"followers": reading["followers"], "followers_seen_at": seen}
    return best


def _name_from_readings(page: dict, readings: list[dict]) -> None:
    """A Page added from the browser's cookie has only its ID, so a placeholder name. Its accounts'
    visits read the real name (older readings carry no ID): the newest one is kept. A name the
    person gave is never replaced (see `library.record_seen`)."""
    if page["name"] != library.PLACEHOLDER_NAME.format(page["page_id"]):
        return
    named = [reading for reading in readings if reading.get("name")]
    if not named:
        return
    name = max(named, key=lambda reading: str(reading.get("seen_at") or ""))["name"]
    library.record_seen(page["page_id"], name=name)
    page["name"] = name


def _pc_personal(account: dict) -> bool:
    """A PC account whose browser is logged in as its personal profile, not switched into a Page:
    what its visit read is not a Page, whatever the screen looked like."""
    if account["where"].get("surface") != "pc":
        return False
    try:
        from backend.services import browser_identity
        found = browser_identity.read(account["profile_id"])
    except Exception:
        return False
    return bool(found and found.get("uid") and not found.get("page_id"))


def _key(name: str) -> str:
    return "".join(char for char in name.casefold() if char.isalnum())


def same_name(a: str, b: str) -> bool:
    """Two names for one thing, allowing an OCR slip or a short suffix: "Insight Lens" and
    "Insight Lense", "Metro News" and "metro news"."""
    a, b = _key(a), _key(b)
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= .85


def _suggestions(active: list[dict], known_pages: list[dict]) -> list[dict[str, Any]]:
    """Accounts with no working Page, grouped by the Page name their visits read. A group whose name
    is also a known Page's name points to it, so the person can add the accounts to that Page.

    A name is only suggested when it matches the account's own name (accounts are named after their
    Page) or a known Page's name; anything else is a misread ("News & media website") or a profile
    that is not the account's Page, and is left out.

    A name that is a person's Facebook name (an identity Phone Manager knows) is left out: on a
    phone, a personal profile that shows a follower count reads like a Page header, so an account
    not switched into its Page would otherwise suggest its own name as a Page.

    Except the account's own login name when the account is named after it too: a phone user whose
    Facebook app works as the Page logs in as the Page, so Phone Manager reads the Page's name as
    the identity's. It is suggested with `own_login_name`, so the person checks that it is a Page
    and not a personal profile with followers before saving it."""
    known = {page["page_id"] for page in known_pages}
    people: dict[str, set[str]] = {}
    for uid, person in _identity_names().items():
        people.setdefault(person.casefold(), set()).add(uid)
    by_name: dict[str, list[str]] = {}
    # Accounts already a current admin of a Page with this name, by profile_id and UID: they are
    # listed under that Page, so they are not suggested to it again (a listed admin whose working
    # Page is unset would otherwise be both the Page's admin and a suggestion for the same name).
    admins_by_name: dict[str, set[str]] = {}
    for page in known_pages:
        by_name.setdefault(page["name"].casefold(), []).append(page["page_id"])
        members = admins_by_name.setdefault(page["name"].casefold(), set())
        for admin in page.get("admins", []):
            if admin.get("removed_at"):
                continue
            if admin.get("account"):
                members.add(admin["account"]["profile_id"])
            if admin.get("uid"):
                members.add(admin["uid"])
    groups: dict[str, dict[str, Any]] = {}
    for account in active:
        reading = account["reading"] or {}
        name = reading.get("name")
        if account["page_id"] in known or not name:
            continue
        logins = people.get(name.casefold())
        own_login = bool(logins) and logins == {account["uid"]} and same_name(name, account["name"])
        if logins and not own_login:
            continue
        if not (same_name(name, account["name"]) or name.casefold() in by_name) or _pc_personal(account):
            continue
        listed = admins_by_name.get(name.casefold())
        if listed and (account["profile_id"] in listed or (account["uid"] and account["uid"] in listed)):
            continue
        group = groups.setdefault(name.casefold(), {"name": name, "accounts": [], "followers": None,
                                                    "matching_pages": by_name.get(name.casefold(), []),
                                                    "own_login_name": False})
        group["own_login_name"] = group["own_login_name"] or own_login
        group["accounts"].append({"profile_id": account["profile_id"], "name": account["name"],
                                  "uid": account["uid"], "where": account["where"],
                                  "state": account["state"], "hold_note": account["hold_note"]})
        if isinstance(reading.get("followers"), int):
            group["followers"] = max(group["followers"] or 0, reading["followers"])
    return sorted(groups.values(), key=lambda group: (-len(group["accounts"]), group["name"].casefold()))


def candidates() -> list[dict[str, Any]]:
    """Identities that can be added as admins: active accounts with a known UID, and identities
    Phone Manager knows (on a phone user or only in backups) that no active account is.

    kind is pc, phone (an account on a phone), on_phone (seen on a phone user that has no account)
    or backup (only in backups). phone and phone_label say which phone it is on now, for the phone
    kinds. phones lists every phone it is on now or was ever seen on or backed up from, each with
    whether it is connected now."""
    devices = android_devices.load_store().get("devices", {})
    backups = _backups()
    history = _phone_history()
    connected = _connected_phones()

    def phone_label(serial: str | None) -> str | None:
        return ((devices.get(serial) or {}).get("label") or serial) if serial else None

    def backup_info(uid: str, now: str | None) -> dict[str, Any]:
        entry = backups.get(uid) or {}
        serials = {android_devices.canonical_serial(serial) for serial in history.get(uid, set()) if serial}
        if now:
            serials.add(now)
        phones = sorted(({"serial": serial, "label": phone_label(serial), "now": serial == now,
                          "connected": serial in connected} for serial in serials),
                        key=lambda phone: (not phone["now"], str(phone["label"]).casefold()))
        return {"backups": entry.get("count", 0), "latest_backup": entry.get("latest"), "phones": phones}

    rows = []
    for entry in accounts():
        if not entry["uid"]:
            continue
        where = entry["where"]
        on_phone = where["surface"] == "phone"
        rows.append({"uid": entry["uid"], "name": entry["name"], "profile_id": entry["profile_id"],
                     "where": where["label"], "kind": "phone" if on_phone else "pc",
                     "phone": where.get("phone") if on_phone else None,
                     "phone_label": phone_label(where.get("phone")) if on_phone else None,
                     "user": where["label"].split(" · ", 1)[-1] if on_phone else None,
                     "state": entry["state"], "page_id": entry["page_id"],
                     **backup_info(entry["uid"], where.get("phone") if on_phone else None)})
    seen = {row["uid"] for row in rows}
    names = _identity_names()
    holders: dict[str, dict[str, Any]] = {}
    try:
        from backend.modules.phone_manager import library as phone_library
        for held in phone_library.current_holders():
            if held.get("uid") and held["uid"] not in holders:
                holders[held["uid"]] = held
    except Exception as error:
        print(f"[Page Manager] Could not read Phone Manager users: {error}")
    for uid in sorted(backups.keys() | names.keys() | holders.keys()):
        if uid in seen:
            continue
        held = holders.get(uid)
        serial = android_devices.canonical_serial(held["phone"]) if held and held.get("phone") else None
        label = phone_label(serial)
        rows.append({"uid": uid, "name": names.get(uid), "profile_id": None,
                     "where": f"{label} · user {held['user_id']} · no account" if held else "Backup only",
                     "kind": "on_phone" if held else "backup", "phone": serial, "phone_label": label,
                     "user": f"user {held['user_id']}" if held else None,
                     "state": None, "page_id": None, **backup_info(uid, serial)})
    return rows


def _update_account_page(profile_id: str, page_id: str | None) -> dict[str, Any]:
    profile_dir = android_devices.PROFILES_DIR / profile_id
    if "/" in profile_id or "\\" in profile_id or profile_id.startswith(".") or not account_store.exists(profile_dir):
        raise PageError("That account does not exist.")
    with creation_lock():
        try:
            config = account_store.read(profile_dir)
        except (OSError, ValueError) as error:
            raise PageError("That account's settings could not be read.") from error
        if android_devices.detached_reason(config.get("runtime")):
            raise PageError("This account lost its phone user and can't work as a Page.")
        account = config.setdefault("account", {})
        if page_id is None:
            account.pop("page_id", None)
        else:
            account["page_id"] = page_id
        account_store.write(profile_dir, config)
    return config


def set_working_page(profile_id: str, page_id: str | None) -> dict[str, Any]:
    """Sets (or clears, with None) the Page an account works as. When the account's UID is known,
    that identity becomes an admin of the Page as well."""
    if page_id is not None and library.get_page(page_id) is None:
        raise PageError("That Page is not in Page Manager.")
    config = _update_account_page(profile_id, page_id)
    uid = (config.get("account") or {}).get("facebook_uid")
    if page_id is not None and isinstance(uid, str) and library.ID_RE.fullmatch(uid):
        library.add_admin(page_id, uid, source=library.ACCOUNT)
    return {"profile_id": profile_id, "page_id": page_id}


def _account_config(profile_id: str) -> dict[str, Any] | None:
    profile_dir = android_devices.PROFILES_DIR / profile_id
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        return None
    try:
        config = account_store.read(profile_dir)
    except (OSError, ValueError):
        return None
    return config if isinstance(config, dict) else None


def record_reading(profile_id: str, reading: dict, when: datetime) -> str | None:
    """Uses a warming visit's reading of the Page an account shows (see `facebook_page.record`).

    An account working as a Page whose link is not known yet gives that Page its ID (see
    `_links_local_page`).

    Returns what happened: "linked" (the account now works as the Page, which is added when new, or
    its Page got its ID), "confirmed" (it already did), "other_page" (it works as another Page;
    nothing changes), or None when the reading names no Page that can be told apart by ID."""
    page_id = reading.get("page_id")
    if not (isinstance(page_id, str) and library.ID_RE.fullmatch(page_id)):
        page_id = library.page_by_username(reading.get("username"))
    if not page_id:
        return None
    config = _account_config(profile_id)
    if config is None or android_devices.detached_reason(config.get("runtime")):
        return None
    account = config.get("account") or {}
    working = account.get("page_id") if isinstance(account.get("page_id"), str) else None
    moved = False
    if working and working != page_id:
        if not _links_local_page(working, page_id, reading):
            return "other_page"
        moved = True  # the Page and every account working as it have its ID now
    seen_at = when.isoformat()
    if library.get_page(page_id) is None:
        try:
            library.create_page(page_id, reading.get("name") or library.PLACEHOLDER_NAME.format(page_id),
                                username=reading.get("username"), source=library.SEEN)
        except PageError:
            pass  # added at the same moment by another reading
    library.record_seen(page_id, name=reading.get("name"), username=reading.get("username"),
                        followers=reading.get("followers"), seen_at=seen_at, profile_id=profile_id)
    if not working:
        _update_account_page(profile_id, page_id)
    uid = account.get("facebook_uid")
    if isinstance(uid, str) and library.ID_RE.fullmatch(uid):
        library.admin_seen(page_id, uid, when.timestamp())
    return "confirmed" if working and not moved else "linked"


def _links_local_page(working: str, page_id: str, reading: dict) -> bool:
    """An account working as a Page whose link is not known yet shows a Page by its ID: that is the
    Page's ID, so the Page moves to it (`change_link`). Not when the reading names another Page, or
    a Page with that ID is already known (the person decides then)."""
    if not library.is_local(working) or library.get_page(page_id) is not None:
        return False
    page = library.get_page(working)
    name = reading.get("name")
    if page is None or (name and not same_name(name, page["name"])):
        return False
    try:
        change_link(working, page_id)
    except PageError as error:
        print(f"[Page Manager] Could not link Page {page['name']} to {page_id}: {error}")
        return False
    return True


def read_pc_identities() -> dict[str, Any]:
    """Reads every PC account's browser identity now (see `browser_identity`): records UIDs not known
    yet and links accounts to the Page their browser acts as. Returns counts and the accounts held."""
    from backend.services import browser_identity
    summary: dict[str, Any] = {"read": 0, "unreadable": 0, "uids_recorded": 0, "linked": 0, "held": []}
    for config in _configs():
        if (config.get("runtime") or {}).get("kind") == android_devices.ANDROID_RUNTIME:
            continue
        result = browser_identity.refresh(config["id"])
        if result is None:
            summary["unreadable"] += 1
            continue
        summary["read"] += 1
        if result["uid_change"] == "recorded":
            summary["uids_recorded"] += 1
        elif result["uid_change"]:
            summary["held"].append({"profile_id": config["id"], "name": config.get("name") or config["id"],
                                    "reason": result["uid_change"]})
        if result["page"] == "linked":
            summary["linked"] += 1
    return summary


def remove_admin(page_id: str, uid: str) -> None:
    """Removes an admin by hand. An account still working as this Page keeps it listed, so it must
    be moved to another Page (or none) first."""
    for entry in accounts():
        if entry["uid"] == uid and entry["page_id"] == page_id:
            raise PageError(f"{entry['name']} works as this Page. Change its working Page first.")
    library.remove_admin(page_id, uid)


def change_link(page_id: str, link: str) -> str:
    """Points a Page at another link. When the link carries another Page ID, the Page moves to it
    with its admins, follower history and restores, and every account working as it follows.
    Refused while a restore for the Page runs. Returns the Page's ID afterwards."""
    from backend.modules.page_manager import restore
    new = library.parse_page_id(link)
    if new == page_id:
        return page_id
    if any(record["page_id"] == page_id for record in library.restores(state=restore.RUNNING)):
        raise PageError("A restore for this Page is running. Change the link when it has finished.")
    library.change_page_id(page_id, new)
    with creation_lock():
        for config in _configs():
            account = config.get("account") or {}
            if account.get("page_id") != page_id:
                continue
            profile_dir = android_devices.PROFILES_DIR / config["id"]
            try:
                current = account_store.read(profile_dir)
                current.setdefault("account", {})["page_id"] = new
                account_store.write(profile_dir, current)
            except (OSError, ValueError) as error:
                print(f"[Page Manager] Could not move {config['id']} to Page {new}: {error}")
    return new


def delete_page(page_id: str) -> None:
    """Deletes a Page and its admin list. Refused while any account works as it."""
    working = [entry["name"] for entry in accounts() if entry["page_id"] == page_id]
    if working:
        raise PageError(f"{', '.join(working)} still work as this Page. Change their working Page first, "
                        "or archive the Page instead.")
    library.delete_page(page_id)
