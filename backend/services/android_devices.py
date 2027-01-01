"""Inventory of physical Android phones and import of Android users as profiles.

A phone is a device; each Android user on it can become one profile. Milestone 1
covers inventory, scanning and import only: Android profiles are created with
automation disabled and never reach the Docker lifecycle.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Callable

from backend.config import DATA_DIR, PROFILES_DIR
from backend.core.resources import phone_reservations
from backend.services import proxy_service
from backend.services.adb_client import (
    STARTUP_COMMAND, AdbClient, AdbError, FACEBOOK_PACKAGE, parse_startup_state, validate_serial, wifi_endpoint_serial,
)
from backend.services.android_agent import AGENT_PACKAGE
from backend.services.profile_service import (
    DEFAULT_RESOURCE_LIMITS, PROFILE_SCHEMA_VERSION, allocate_profile_identity, atomic_write_json,
    compatibility_fingerprint, creation_lock, resolve_requested_environment, utc_now, validate_timezone,
)
from backend.stores import accounts as account_store, sql_devices
from backend.db.runtime import database_for, transaction_for

DEVICES_FILE = DATA_DIR / "android_devices.json"
ANDROID_RUNTIME = "android_user"
CONTROL_USER_ID = 0
LINEAGE_SETUP_WIZARD = "org.lineageos.setupwizard"
QUICKSTEP_LAUNCHER = "com.android.launcher3/.uioverrides.QuickstepLauncher"
HOME_INTENT = ("-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME")
DIRECT_BOOT_MATCH_FLAGS = str(0x00040000 | 0x00080000)
AUTOMATION_UNAVAILABLE = "android_automation_unavailable"
SWITCH_READY_TIMEOUT_S = 15.0
SWITCH_POLL_S = 0.5
_store_lock = threading.Lock()
_switch_locks: dict[str, threading.Lock] = {}
# The step the phone's running switch has reached, so a second viewer can show it instead of an error.
_switch_steps: dict[str, str] = {}


class DeviceNotFound(LookupError):
    pass


class PhoneProxyUnavailable(RuntimeError):
    """No eligible pool proxy has room for the new phone account."""


_shared_client: AdbClient | None = None


def _client() -> AdbClient:
    """One client for the whole backend, so its phone list is shared. A new client per call listed every
    phone (one adb call each) before its first command: with many phones connected, the queue's checks
    took minutes and phones sat idle with posts waiting."""
    global _shared_client
    if _shared_client is None:
        _shared_client = AdbClient()
    return _shared_client


def load_store() -> dict[str, Any]:
    if database := database_for("accounts", DEVICES_FILE):
        return sql_devices.load(database)
    try:
        data = json.loads(DEVICES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("devices"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"devices": {}}


def canonical_serial(serial: str, *, devices: dict[str, Any] | None = None) -> str:
    if devices is None:
        devices = load_store()["devices"]
    return next((key for key, value in devices.items()
                 if serial == key or serial in value.get("aliases", [])), serial)


def _save_store(store: dict[str, Any]) -> None:
    if database := database_for("accounts", DEVICES_FILE):
        sql_devices.save(database, store["devices"])
        return
    atomic_write_json(DEVICES_FILE, store)


def read_profile_runtime(profile_id: str, root: Path | None = None) -> dict | None:
    try:
        config = account_store.read((root or PROFILES_DIR) / profile_id)
    except (OSError, ValueError):
        return None
    runtime = config.get("runtime")
    if isinstance(runtime, dict) and runtime.get("kind") == ANDROID_RUNTIME:
        runtime = {**runtime, "device_serial": canonical_serial(runtime.get("device_serial"))}
    return runtime if isinstance(runtime, dict) else None


DETACHED_MESSAGE = ("This account's Android user was restored over with another Facebook identity, so the "
                    "account has no phone user any more. It is kept on hold; the identity now on that user can be "
                    "imported as a new account.")


def detached_reason(runtime: dict | None) -> str | None:
    """Why a phone account can't be used because a restore took its Android user, or None."""
    if runtime and runtime.get("kind") == ANDROID_RUNTIME and runtime.get("detached"):
        return DETACHED_MESSAGE
    return None


# Which Facebook identity (UID) an Android user was last seen to hold, set by the Phone Manager module
# when it is installed: (serial, user_id, user_serial) -> UID or None.
_identity_source = None


def use_identity_source(source) -> None:
    global _identity_source
    _identity_source = source


def identity_owner(uid: str, except_profile: str | None = None) -> dict | None:
    """The active (not detached) account, PC or phone, that already is this Facebook identity."""
    if not PROFILES_DIR.exists():
        return None
    for folder in sorted(PROFILES_DIR.iterdir()):
        if folder.name == except_profile:
            continue
        try:
            config = account_store.read(folder)
        except (OSError, ValueError):
            continue
        if (config.get("account") or {}).get("facebook_uid") == uid and not detached_reason(config.get("runtime")):
            return {"profile_id": config.get("id") or folder.name, "name": config.get("name") or folder.name}
    return None


class IdentityTaken(ValueError):
    """The Android user's Facebook identity is already another account. On another device it may
    become a second account, but only on that account's proxy, after the person confirms."""

    def __init__(self, message: str, owner: dict, proxy: dict | None, can_share: bool):
        super().__init__(message)
        self.owner, self.proxy, self.can_share = owner, proxy, can_share

    def detail(self) -> dict:
        return {"error": str(self), "code": "identity_taken", "owner": self.owner, "proxy": self.proxy,
                "can_share": self.can_share}


def _owner_device(owner_id: str) -> str | None:
    """The phone an account lives on, or None for a PC account."""
    try:
        config = account_store.read(PROFILES_DIR / owner_id)
    except (OSError, ValueError):
        return None
    runtime = config.get("runtime") or {}
    return canonical_serial(runtime.get("device_serial")) if runtime.get("kind") == ANDROID_RUNTIME else None


def _owner_proxy(owner_id: str) -> dict | None:
    proxy = next((p for p in proxy_service.load_proxy_pool() if owner_id in proxy_service.holders(p)), None)
    return {"id": proxy["id"], "label": f"{proxy.get('host')}:{proxy.get('port')}"} if proxy and proxy.get("id") else None


def matches_user(runtime: dict, phone: str, user_id: int, user_serial: int | None) -> bool:
    return (user_serial is not None and runtime.get("android_user_serial") == user_serial
            and runtime.get("android_user_id") == user_id
            and canonical_serial(runtime.get("device_serial")) == canonical_serial(phone))


def _update_account(profile_id: str, change, *, binding: tuple[str, int, int] | None = None) -> bool:
    profile_dir = PROFILES_DIR / profile_id
    with creation_lock():
        try:
            config = account_store.read(profile_dir)
        except (OSError, ValueError):
            return False
        if binding is not None and not matches_user(config.get("runtime") or {}, *binding):
            return False
        if change(config) is False:
            return False
        account_store.write(profile_dir, config)
    return True


def set_facebook_uid(profile_id: str, uid: str, *, binding: tuple[str, int, int] | None = None) -> bool:
    """Records which Facebook identity the account is. Only ever set once: an account is one identity.
    The note kept about the identity fills an account with none; an account's own note becomes the
    identity's when it has none yet."""
    from backend.modules.phone_manager import library  # imports nothing of this app
    remembered = library.identity_notes(uid)
    own_notes = ""

    def change(config):
        nonlocal own_notes
        account = config.setdefault("account", {})
        if account.get("facebook_uid"):
            return False
        account["facebook_uid"] = uid
        own_notes = (account.get("notes") or "").strip()
        if not own_notes and remembered:
            account["notes"] = remembered
    if not _update_account(profile_id, change, binding=binding):
        return False
    library.set_identity_notes(uid, own_notes, only_if_empty=True)
    return True


def save_identity_notes(uid: str, notes: str | None, *, except_profile: str | None = None) -> list[str]:
    """Keeps the note about a Facebook identity, on the identity and on every account that is it
    (PC or phone, unlinked ones too). Returns the accounts whose note changed."""
    from backend.modules.phone_manager import library  # imports nothing of this app
    notes = library.clean_notes(notes)
    library.set_identity_notes(uid, notes)
    changed: list[str] = []
    for folder in sorted(PROFILES_DIR.iterdir()) if PROFILES_DIR.exists() else []:
        if folder.name == except_profile:
            continue

        def change(config):
            account = config.get("account") or {}
            if account.get("facebook_uid") != uid or (account.get("notes") or "") == notes:
                return False
            account["notes"] = notes
            config["account"] = account
            config["updated_at"] = utc_now()
        if _update_account(folder.name, change):
            changed.append(folder.name)
    return changed


def fill_facebook_name(profile_id: str, name: str | None, *, binding: tuple[str, int, int] | None = None) -> bool:
    """Gives an account still named by a stand-in its Facebook name. A name someone chose is kept.
    The phone takes the new name the next time the account opens."""
    from backend.services.android_ownership import DETAILS_PENDING  # imports this module
    name = _facebook_name(name)

    def change(config):
        account = config.get("account") or {}
        if not name or not account.get(NAME_FROM_FACEBOOK):
            return False
        account.pop(NAME_FROM_FACEBOOK, None)
        config["account"] = account
        config["name"] = name
        config[DETAILS_PENDING] = True
        config["updated_at"] = utc_now()
    return bool(name) and _update_account(profile_id, change, binding=binding)


def hold_account(profile_id: str, note: str, *, binding: tuple[str, int, int] | None = None) -> bool:
    """Puts the account on hold (nothing automatic runs for it) with the reason."""
    from backend.services import account_hold

    def change(config):
        if account_hold.on_hold(config):
            return False
        account_hold.hold(config, note, datetime.now(dt_timezone.utc))
    return _update_account(profile_id, change, binding=binding)


def detach_from_user(profile_id: str, reason: str, *, binding: tuple[str, int, int] | None = None) -> bool:
    """A restore put another Facebook identity into this account's Android user. An account is one
    identity, so it no longer has a phone user: it is unlinked (the user it had is kept in
    `runtime.detached`) and put on hold. Nothing is deleted. False if it was not linked."""
    from backend.services import account_hold
    profile_dir = PROFILES_DIR / profile_id
    with creation_lock():
        try:
            config = account_store.read(profile_dir)
        except (OSError, ValueError):
            return False
        runtime = config.get("runtime") or {}
        if runtime.get("kind") != ANDROID_RUNTIME or runtime.get("android_user_id") is None:
            return False
        if binding is not None and not matches_user(runtime, *binding):
            return False
        now = datetime.now(dt_timezone.utc)
        runtime["detached"] = {"since": now.isoformat(), "reason": reason[:300],
                               "android_user_id": runtime.get("android_user_id"),
                               "android_user_serial": runtime.get("android_user_serial")}
        runtime["android_user_id"] = None
        runtime["android_user_serial"] = None
        config["runtime"] = runtime
        account_hold.hold(config, "Android user restored over with another identity", now)
        account_store.write(profile_dir, config)
    return True


def remove_detached_account(profile_id: str) -> bool:
    """Removes an account that a restore took the Android user of. Its identity lives on only in
    the "Before restore" backup taken before the restore; restoring that backup brings it back as a
    new account. Frees its proxy and deletes its folder. Only an account `detach_from_user` has
    unlinked is removed. False if it was not removed."""
    import shutil
    path = PROFILES_DIR / profile_id
    with creation_lock():
        try:
            config = account_store.read(path)
        except (OSError, ValueError):
            return False
        if not detached_reason(config.get("runtime")):
            return False
        from backend.modules.phone_manager.identities import keep_attention
        keep_attention(profile_id)
        proxy_service.release_proxy(profile_id)
        account_store.remove(path)
        shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def is_android_profile(profile_id: str) -> bool:
    runtime = read_profile_runtime(profile_id)
    return bool(runtime and runtime.get("kind") == ANDROID_RUNTIME)


def ensure_not_android(profile_id: str, action: str) -> None:
    """Android profiles have no container; refuse container and automation paths."""
    if is_android_profile(profile_id):
        raise ValueError(f"{action} is not available for Android phone profiles yet.")


def linked_profiles(root: Path | None = None, *, devices: dict[str, Any] | None = None) -> list[dict]:
    root = root or PROFILES_DIR
    linked = []
    if not root.exists():
        return linked
    if devices is None:
        devices = load_store()["devices"]
    aliases = {alias: key for key, device in devices.items()
               for alias in (key, *device.get("aliases", []))}
    for entry, config in account_store.inventory(root):
        runtime = config.get("runtime") or {}
        if runtime.get("kind") == ANDROID_RUNTIME:
            serial = runtime.get("device_serial")
            runtime = {**runtime, "device_serial": aliases.get(serial, serial)}
            linked.append({"profile_id": config.get("id") or entry.name, "name": config.get("name") or entry.name,
                           "runtime": runtime})
    return linked


def _profile_for(links: list[dict], serial: str, user_id: int, user_serial: int | None) -> dict | None:
    serial = canonical_serial(serial)
    for link in links:
        runtime = link["runtime"]
        if runtime.get("device_serial") != serial or runtime.get("android_user_id") != user_id:
            continue
        stored_serial = runtime.get("android_user_serial")
        # A recreated Android user can reuse an id; it must not inherit the old profile.
        if stored_serial is not None and user_serial is not None and stored_serial != user_serial:
            continue
        return link
    return None


def _ownership_reader(client: AdbClient):
    from backend.services import android_ownership  # imports this module
    return lambda serial: android_ownership.phone_role(client, serial)


def _root_reads(client: AdbClient) -> tuple:
    """The health reads about root, which a scan reads again (root is turned on and off by hand)."""
    # ADB as root: none of the phone's users may be used meanwhile (`ensure_not_rooted`).
    return (("adb_root", lambda serial: "uid=0(root)" in client.shell(serial, "id")),
            # The phone itself rooted (su or Magisk): Facebook can see it, so it is pointed out.
            ("root", client.root_signs),
            # Whether `adb root` can work: Phone Manager's read, backup and restore need it.
            ("root_available", client.root_available))


def _read_all(serial: str, reads: tuple) -> dict:
    """Runs read-only checks at once: the read takes as long as the slowest one, not their sum."""
    def read_one(read) -> Any:
        try:
            return read(serial)
        except AdbError:
            return None

    with ThreadPoolExecutor(max_workers=len(reads)) as pool:
        values = list(pool.map(read_one, [read for _, read in reads]))
    return {key: value for (key, _), value in zip(reads, values)}


def _health(client: AdbClient, serial: str) -> dict:
    """Read-only checks, run at once: the read takes as long as the slowest one (`top`), not their sum."""
    reads = (("battery", client.battery), ("free_storage_mb", client.free_storage_mb),
             ("storage_total_mb", client.total_storage_mb), ("cpu_percent", client.cpu_percent),
             ("memory", client.memory), ("timezone", client.timezone_state),
             ("user_switcher", client.user_switcher_enabled),
             ("current_user", client.current_user), ("max_users", client.max_users),
             ("facebook_version", client.package_version), ("ownership", _ownership_reader(client)),
             *_root_reads(client))
    return _read_all(serial, reads)


# Each phone's last health read. The phone list (polled every 20 s on every page) reads a phone only
# when it has none: once after it connects. Reading is about 15 adb processes per phone, and doing it
# for every phone on every poll made the whole app slow with many phones. After that a phone is read
# again only when someone opens it on the Devices screen (`read_device_health`); a scan, a switch or a
# timezone change keeps the fields they know up to date (a scan re-reads root).
_health_cache: dict[str, dict] = {}
_health_cache_lock = threading.Lock()


def _update_health(serial: str, **fields: Any) -> None:
    with _health_cache_lock:
        if (cached := _health_cache.get(serial)) is not None:
            _health_cache[serial] = {**cached, **fields}


def _cached_health(client: AdbClient, serial: str) -> dict:
    with _health_cache_lock:
        cached = _health_cache.get(serial)
    if cached is not None:
        return cached
    health = _health(client, serial)
    with _health_cache_lock:
        _health_cache[serial] = health
    return health


def read_device_health(serial: str) -> dict:
    """Reads one phone's health now and returns the phone as the list shows it."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    client = _client()
    connected = {device["serial"]: device for device in client.devices()}
    serial = next((key for key, value in connected.items() if serial == key or serial in value.get("aliases", [])), serial)
    live = connected.get(serial)
    if not live or live["state"] != "device":
        raise DeviceNotFound("This phone is not connected. Check the USB cable and that USB debugging is on.")
    health = _health(client, serial)
    with _health_cache_lock:
        _health_cache[serial] = health
    device = next((d for d in list_devices()["devices"] if d["serial"] == serial), None)
    if device is None:
        raise DeviceNotFound("This phone is not connected. Check the USB cable and that USB debugging is on.")
    return device


def _merge_wifi_records(store: dict[str, Any]) -> bool:
    """Folds a saved wireless debugging entry into the record of the phone its name carries.

    Such an entry can be left behind with no link to the phone's record, and the phone may never
    connect over Wi-Fi again to reveal the link. The phone's record wins; its old name stays an alias.
    """
    changed = False
    for name, record in list(store["devices"].items()):
        serial = wifi_endpoint_serial(name)
        target = store["devices"].get(serial) if serial else None
        if target is None:
            continue
        aliases = {serial, name, *record.get("aliases", []), *target.get("aliases", [])}
        store["devices"][serial] = {**record, **target, "serial": serial, "aliases": sorted(aliases)}
        del store["devices"][name]
        changed = True
    return changed


def list_devices() -> dict:
    """Every known phone, with each online phone's last health read (read now only if it has none)."""
    _ensure_auto_warming_migrated()
    client = _client()
    adb_error = None
    connected: dict[str, dict] = {}
    try:
        connected = {device["serial"]: device for device in client.devices()}
    except AdbError as exc:
        adb_error = str(exc)
    with _store_lock:
        store = load_store()
        changed = False
        for serial, device in connected.items():
            if device["state"] != "device":
                continue
            aliases = set(device.get("aliases", [serial]))
            # Retain settings, scans and labels from previously remembered endpoints.
            saved = store["devices"].get(serial, {})
            aliases.update(saved.get("aliases", []))
            for alias, record in list(store["devices"].items()):
                if alias != serial and (alias in aliases or aliases.intersection(record.get("aliases", []))):
                    saved = {**record, **saved}
                    aliases.update(record.get("aliases", []))
                    del store["devices"][alias]
            if saved or aliases != {serial}:
                store["devices"][serial] = {**saved, "serial": serial, "aliases": sorted(aliases)}
                store["devices"][serial].setdefault("label", device.get("model") or serial)
                store["devices"][serial].setdefault("first_seen", utc_now())
                changed = True
        for serial, device in connected.items():
            if device["state"] == "device" and serial not in store["devices"]:
                store["devices"][serial] = {"serial": serial, "label": device.get("model") or serial,
                                            "first_seen": utc_now()}
                changed = True
            if serial in store["devices"] and device["state"] == "device":
                store["devices"][serial]["last_seen"] = utc_now()
                changed = True
        changed = _merge_wifi_records(store) or changed
        if changed:
            _save_store(store)
    links = linked_profiles()
    devices = []
    serials = list(store["devices"]) + [s for s in connected if s not in store["devices"]]
    online = [serial for serial in serials if (connected.get(serial) or {}).get("state") == "device"]
    with _health_cache_lock:  # a phone read again after it reconnects, not from before it left
        for serial in [serial for serial in _health_cache if serial not in online]:
            del _health_cache[serial]
    # Phones are read at once too, so more phones do not make a refresh slower.
    with ThreadPoolExecutor(max_workers=max(1, len(online))) as pool:
        healths = dict(zip(online, pool.map(lambda serial: _cached_health(client, serial), online)))
    for serial in serials:
        saved = store["devices"].get(serial, {"serial": serial, "label": serial})
        live = connected.get(serial)
        state = live["state"] if live else "offline"
        entry = {**saved, "state": state, "connection": (live or {}).get("connection"),
                 "one_account_at_a_time": saved.get("one_account_at_a_time", True),
                 "switch_from_app_only": saved.get("switch_from_app_only", True),
                 "active_hours": saved.get("active_hours", True),
                 "auto_warming": saved.get("auto_warming") is True,
                 "model": saved.get("model") or (live or {}).get("model"),
                 "profile_count": sum(1 for link in links if link["runtime"].get("device_serial") == serial),
                 "health": None}
        if state == "device":
            entry["health"] = healths[serial]
            # The phone file is the truth; the saved role covers a phone that is unplugged.
            entry.update(healths[serial].get("ownership") or {})
        entry.setdefault("role", saved.get("role", "unclaimed"))
        entry.setdefault("primary_name", saved.get("primary_name"))
        entry.pop("pin", None)
        entry["pin_set"] = bool(saved.get("pin"))
        entry["job"] = _job_summary(serial, links)
        devices.append(with_facebook_identities(entry))
    return {"adb_available": adb_error is None, "adb_error": adb_error, "devices": devices}


def _job_summary(serial: str, links: list[dict]) -> dict | None:
    """What holds the phone now, for its status: {activity, profile_id, account_name}; None when idle."""
    record = phone_reservations.holder(serial)
    if not record:
        return None
    holder = str(record.get("holder") or "")
    profile_id = record.get("profile_id")
    name = next((link["name"] for link in links if link["profile_id"] == profile_id), None) if profile_id else None
    return {"activity": JOB_ACTIVITY.get(holder.split(":", 1)[0], "running a job"), "profile_id": profile_id,
            "account_name": name}


def scan_device(serial: str, full: bool = False) -> dict:
    """Lists the phone's Android users and what each one's companion app holds.

    A quick scan (the default, and every automatic one) reads only running users' companion apps;
    a stopped user keeps what was last read from it, as nothing can change it while it is stopped
    except another PC. Reading a stopped user means starting it for a few seconds, so only a `full`
    scan, or a stopped user never read before, does that, and only when it is safe (see
    `_start_refused`). A full scan holds the phone throughout, so no switch or queued post runs
    while users are started one by one; it is refused while either is running."""
    validate_serial(serial)
    if not full:
        return _scan(serial, False)
    with phone_lock(serial):
        return _scan(serial, True)


def _start_refused(account_zone: str | None, phone_zone: str | None, job_running: bool) -> str | None:
    """Why a stopped user must not be started to read it, or None. Started, its Facebook may wake
    up and see the phone's time zone, which is another account's, so the two must match."""
    if job_running:
        return "Not read: the phone is running a queued post. Scan again when it finishes."
    if not phone_zone:
        return "Not read: the phone's time zone couldn't be read."
    if not account_zone:
        return "Not read: its account's time zone isn't known. Switch to this user to read it."
    if account_zone != phone_zone:
        return (f"Not read: its account is on {account_zone}, but the phone is on {phone_zone}. "
                "Switch to this user to read it.")
    return None


def _account_zone(link: dict | None, known_agent: dict | None) -> str | None:
    """The time zone the user's account lives on: its proxy's, else what its companion app last said."""
    if link:
        from backend.services import android_network  # imports this module
        try:
            proxy = android_network._account(link["profile_id"])[2]
        except (DeviceNotFound, ValueError, KeyError):
            proxy = None
        if proxy and proxy.get("timezone"):
            return proxy["timezone"]
    return ((known_agent or {}).get("account") or {}).get("timezone")


def _scan(serial: str, full: bool) -> dict:
    from backend.services import android_ownership  # imports this module
    serial = canonical_serial(serial)
    client = _client()
    connected = {device["serial"]: device for device in client.devices()}
    serial = next((key for key, value in connected.items() if serial == key or serial in value.get("aliases", [])), serial)
    live = connected.get(serial)
    if not live:
        raise DeviceNotFound("This phone is not connected. Check the USB cable and that USB debugging is on.")
    if live["state"] != "device":
        raise AdbError("Allow USB debugging on the phone, then scan again." if live["state"] == "unauthorized"
                       else f"The phone is {live['state']}. Reconnect it and scan again.")
    properties = client.properties(serial)
    users = client.users(serial)
    user_serials = client.user_serials(serial)
    current = client.current_user(serial)
    links = linked_profiles()
    earlier = (load_store()["devices"].get(serial) or {}).get("last_scan") or {}
    # One call per app answers for every user; asking user by user takes seconds on a phone with many.
    facebook_users = _installed_users(client, serial, FACEBOOK_PACKAGE)
    agent_users = _installed_users(client, serial, AGENT_PACKAGE)
    earlier_rows = {row.get("user_id"): row for row in earlier.get("users") or []}
    job_running = not full and job_on(serial) is not None  # a full scan holds the phone instead
    phone_zone: list[str | None] = []  # read once, only if a stopped user needs starting
    rows = []
    for user in users:
        user_serial = user_serials.get(user.user_id)
        if facebook_users is not None:
            facebook_installed = user.user_id in facebook_users
        else:
            try:
                facebook_installed = client.package_installed(serial, user.user_id, FACEBOOK_PACKAGE)
            except AdbError:
                facebook_installed = None
        link = _profile_for(links, serial, user.user_id, user_serial)
        known = earlier_rows.get(user.user_id) or {}
        same_user = known.get("user_serial") == user_serial  # it changes when a user ID is reused
        # Read fine before: nothing but another PC can change it while it is stopped.
        keep = not full and not user.running and same_user and (known.get("agent") or {}).get("readable") is True
        needs_start = (not user.running and user.user_id != CONTROL_USER_ID
                       and (agent_users is None or user.user_id in agent_users))
        note = None
        if not keep and needs_start:
            if not phone_zone:
                try:
                    phone_zone.append(client.timezone_state(serial).get("zone"))
                except AdbError:
                    phone_zone.append(None)
            note = _start_refused(_account_zone(link, known.get("agent") if same_user else None),
                                  phone_zone[0], job_running)
        if keep:
            agent = known["agent"]
        elif note:
            agent = known.get("agent") if same_user else None
        else:
            try:
                agent = android_ownership.read_user(client, serial, user.user_id,
                                                    None if agent_users is None else user.user_id in agent_users)
            except AdbError as exc:
                agent = {"readable": False, "reason": str(exc)}
        rows.append({
            "user_id": user.user_id, "name": user.name, "user_serial": user_serial,
            "running": user.running, "current": user.user_id == current,
            "control_user": user.user_id == CONTROL_USER_ID,
            "facebook_installed": facebook_installed,
            "profile_id": link["profile_id"] if link else None,
            "profile_name": link["name"] if link else None,
            "agent": agent,
            "agent_note": note,
        })
    now = utc_now()
    # The remembered read shows the user now on screen, and root as it is now: Rooted debugging is
    # turned on and off by hand, and a rescan is how the person checks it.
    with _health_cache_lock:
        remembered = serial in _health_cache  # with none, the next list reads everything anyway
    _update_health(serial, current_user=current,
                   **(_read_all(serial, _root_reads(client)) if remembered else {}))
    scan = {"scanned_at": now, "current_user": current, "users": rows,
            "full_scan_at": now if full else earlier.get("full_scan_at")}
    ownership = android_ownership.phone_role(client, serial)
    with _store_lock:
        store = load_store()
        saved = store["devices"].setdefault(serial, {"serial": serial, "first_seen": utc_now()})
        saved.update({key: value for key, value in properties.items() if value is not None})
        saved.setdefault("label", properties.get("model") or serial)
        saved.update(last_seen=utc_now(), last_scan=scan, **ownership)
        _save_store(store)
    result = {**saved, "state": live["state"], "connection": live["connection"], "pin_set": bool(saved.get("pin"))}
    result.pop("pin", None)
    return with_facebook_identities(result)


def _note_current_user(serial: str) -> None:
    """One quick read after a switch, so the remembered health read shows who is on screen."""
    with _health_cache_lock:
        if serial not in _health_cache:
            return
    try:
        _update_health(serial, current_user=_client().current_user(serial))
    except AdbError:
        pass


def with_facebook_identities(device: dict) -> dict:
    """The device with each scanned user's last Facebook identity from Phone Manager (who a read,
    backup or restore found logged in): `facebook_identity` is {uid, name, how, at}, uid None when
    no account was logged in, or None when Phone Manager never looked. Nothing is read from the phone."""
    scan = device.get("last_scan")
    if not isinstance(scan, dict) or not scan.get("users"):
        return device
    try:
        from backend.modules.phone_manager import library as phone_library
        holders = phone_library.current_holders()
    except Exception as exc:
        print(f"[Android] Could not read Phone Manager identities: {exc}")
        return device
    serial = canonical_serial(device.get("serial") or "")
    found: dict[tuple[int, int | None], dict] = {}
    for held in holders:
        if canonical_serial(held.get("phone") or "") != serial:
            continue
        key = (held["user_id"], held.get("user_serial"))
        if key not in found or (held.get("at") or 0) > (found[key].get("at") or 0):
            found[key] = held
    admin_of, page_names = _page_admins()
    admin_counts = _page_admin_counts() if page_names else {}
    users = []
    for user in scan["users"]:
        held = found.get((user.get("user_id"), user.get("user_serial")))
        if held is None and user.get("user_serial") is None:
            held = next((row for (user_id, _), row in found.items() if user_id == user.get("user_id")), None)
        identity = {key: held.get(key) for key in ("uid", "name", "how", "at")} if held else None
        # The Pages this user's Facebook account belongs to: the linked account's working Page, and
        # every Page Page Manager lists its identity (or the linked account's) as an admin of.
        account = _account_of(user.get("profile_id"))
        working = account.get("page_id") if isinstance(account.get("page_id"), str) else None
        uids = {uid for uid in ((identity or {}).get("uid"), account.get("facebook_uid")) if isinstance(uid, str)}
        page_ids = ([working] if working else []) + sorted(
            {page_id for uid in uids for page_id in admin_of.get(uid, ())} - {working}, key=lambda page_id: page_names.get(page_id, page_id))
        row = {**user, "facebook_identity": identity,
               "facebook_pages": [{"page_id": page_id, "name": page_names.get(page_id), "working": page_id == working,
                                   "live_admins": (admin_counts.get(page_id) or {}).get("live"),
                                   "admin_count": (admin_counts.get(page_id) or {}).get("total")}
                                  for page_id in page_ids]}
        stale = None if user.get("profile_id") else _stale_agent_label(serial, user, identity)
        if stale:
            # The companion app still names an account this user no longer holds: offering to add it
            # would make an account under the wrong name, so the user is offered as a new one instead.
            agent = row["agent"]
            row["agent"] = {**agent, "account": {**agent["account"], "profile_id": None}}
            row["agent_note"] = row.get("agent_note") or stale
        users.append(row)
    return {**device, "last_scan": {**scan, "users": users}}


def _stale_agent_label(serial: str, user: dict, identity: dict | None) -> str | None:
    """Why the account the companion app names for this user is no longer on it, or None. It is when
    a restore unlinked that account from this very user, or when this PC knows that account's
    Facebook UID and Phone Manager last saw another one logged in on the user."""
    agent = user.get("agent")
    label = (agent.get("account") or {}) if isinstance(agent, dict) else {}
    profile_id = label.get("profile_id")
    if not isinstance(profile_id, str) or not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        return None
    try:
        config = account_store.read(PROFILES_DIR / profile_id)
    except (OSError, ValueError):
        return None  # set up by another PC: nothing here says it is stale
    if not isinstance(config, dict):
        return None
    name = config.get("name") or label.get("name") or profile_id
    detached = ((config.get("runtime") or {}).get("detached") or {})
    if (detached and detached.get("android_user_id") == user.get("user_id")
            and detached.get("android_user_serial") == user.get("user_serial")
            and canonical_serial((config.get("runtime") or {}).get("device_serial") or "") == serial):
        return f"{name} was unlinked from this user when another Facebook account was restored into it."
    held_uid = (identity or {}).get("uid")
    own_uid = (config.get("account") or {}).get("facebook_uid")
    if isinstance(held_uid, str) and isinstance(own_uid, str) and held_uid != own_uid:
        return f"This user no longer holds {name}'s Facebook account."
    return None


def _page_admins() -> tuple[dict[str, set[str]], dict[str, str]]:
    """From Page Manager: the Pages each UID is a (not removed) admin of, and every Page's name."""
    try:
        from backend.modules.page_manager import library as page_library
        admin_of: dict[str, set[str]] = {}
        names: dict[str, str] = {}
        for page in page_library.pages():
            names[page["page_id"]] = page["name"]
            for row in page["admin_rows"]:
                if not row.get("removed_at"):
                    admin_of.setdefault(row["uid"], set()).add(page["page_id"])
        return admin_of, names
    except Exception as exc:
        print(f"[Android] Could not read Page Manager: {exc}")
        return {}, {}


def _page_admin_counts() -> dict[str, dict[str, int]]:
    """From Page Manager: per Page ID, its live admins and all its admins."""
    try:
        from backend.modules.page_manager import pages as page_overview
        return page_overview.admin_counts()
    except Exception as exc:
        print(f"[Android] Could not count Page admins: {exc}")
        return {}


def _account_of(profile_id: str | None) -> dict:
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        return {}
    try:
        config = account_store.read(PROFILES_DIR / profile_id)
    except (OSError, ValueError):
        return {}
    account = config.get("account") if isinstance(config, dict) else None
    return account if isinstance(account, dict) else {}


def agent_from_status(status: dict) -> dict:
    """A scan row's `agent` from the companion app's `status` reply: its account and saved proxy
    (never the password)."""
    account = status.get("account") or {}
    saved = status.get("saved_proxy") or ""
    host, _, port = saved.rpartition(":")
    return {
        "readable": True, "version": status.get("version"),
        "account": {key: account.get(key) for key in ("profile_id", "name", "group", "exit_ip", "timezone")},
        "pin_set": bool(account.get("pin_set")),
        "proxy": {"host": host, "port": int(port), "username": status.get("saved_username") or ""}
        if host and port.isdigit() else None,
    }


def save_agent_status(serial: str, user_id: int, status: dict) -> None:
    """Puts a fresh companion app reading on this user's scan row. A scan keeps the last reading of
    a stopped user, so without this the row would show what the app held before this PC changed it."""
    serial = canonical_serial(serial)
    agent = agent_from_status(status)
    with _store_lock:
        store = load_store()
        rows = ((store["devices"].get(serial) or {}).get("last_scan") or {}).get("users") or []
        row = next((row for row in rows if row.get("user_id") == user_id), None)
        if row is not None and row.get("agent") != agent:
            row["agent"] = agent
            _save_store(store)


def forget_saved_agent(serial: str, user_id: int) -> None:
    """Drops what the last scan read from this user's companion app, so the next scan asks it
    again. A scan keeps it for a stopped user, which is right unless this PC just changed it."""
    serial = canonical_serial(serial)
    with _store_lock:
        store = load_store()
        rows = ((store["devices"].get(serial) or {}).get("last_scan") or {}).get("users") or []
        row = next((row for row in rows if row.get("user_id") == user_id), None)
        if row is not None:
            row["agent"] = None
            _save_store(store)


def _installed_users(client: AdbClient, serial: str, package: str) -> set[int] | None:
    try:
        return client.installed_users(serial, package)
    except AdbError:
        return None  # each user is then asked on its own


def update_device_record(serial: str, **changes: Any) -> dict:
    """Saves fields of this PC's record of a phone, e.g. its last known role."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    with _store_lock:
        store = load_store()
        saved = store["devices"].setdefault(serial, {"serial": serial, "label": serial, "first_seen": utc_now()})
        saved.update(changes)
        _save_store(store)
        return dict(saved)


def rename_device(serial: str, label: str) -> dict:
    validate_serial(serial)
    serial = canonical_serial(serial)
    label = label.strip()
    if not label or len(label) > 80:
        raise ValueError("Device name must be 1-80 characters")
    with _store_lock:
        store = load_store()
        if serial not in store["devices"]:
            raise DeviceNotFound("Device not found")
        store["devices"][serial]["label"] = label
        _save_store(store)
        return store["devices"][serial]


def forget_device(serial: str) -> None:
    validate_serial(serial)
    serial = canonical_serial(serial)
    if any(link["runtime"].get("device_serial") == serial for link in linked_profiles()):
        raise ValueError("Delete or move this phone's accounts before removing the phone.")
    with _store_lock:
        store = load_store()
        if store["devices"].pop(serial, None) is None:
            raise DeviceNotFound("Device not found")
        _save_store(store)


def user_readiness(client: AdbClient, serial: str, user_id: int) -> dict:
    """Ready means: user N is current and running, the screen is awake, and no lock screen shows.

    `am get-current-user` reports the new user before it is running, and a
    switched-to user starts with the screen off and the lock screen up, so all
    four are checked. An unreadable value counts as not ready.
    """
    current = client.current_user(serial)
    running = next((user.running for user in client.users(serial) if user.user_id == user_id), False)
    awake = client.screen_awake(serial)
    locked = client.lock_screen_showing(serial) if awake else None
    if current != user_id:
        reason = "The phone has not switched to this user yet."
    elif not running:
        reason = "The Android user is still starting."
    elif awake is None:
        reason = "Couldn’t read whether the phone’s screen is on."
    elif not awake:
        reason = "The phone’s screen is off."
    elif locked is None:
        reason = "Couldn’t read the phone’s lock screen state."
    elif locked:
        reason = "The lock screen is showing. Remove the PIN or pattern lock for this user; automation never enters it."
    else:
        reason = None
    return {"current_user": current, "running": running, "screen_awake": awake,
            "lock_screen_showing": locked, "ready": reason is None, "reason": reason}


def utc_offset(zone: str, at: datetime | None = None) -> timedelta | None:
    return (at or datetime.now(dt_timezone.utc)).astimezone(ZoneInfo(zone)).utcoffset()


def account_timezones(serial: str) -> list[dict]:
    """Each account on this phone with its proxy's saved timezone (None when it has none)."""
    pool = {proxy.get("id"): proxy for proxy in proxy_service.load_proxy_pool()}
    accounts = []
    for link in linked_profiles():
        if link["runtime"].get("device_serial") != serial:
            continue
        try:
            config = account_store.read(PROFILES_DIR / link["profile_id"])
        except (OSError, ValueError):
            continue
        proxy = pool.get((config.get("network") or {}).get("proxy_id"))
        accounts.append({"profile_id": link["profile_id"], "name": link["name"],
                         "timezone": (proxy or {}).get("timezone") or None})
    return accounts


def set_timezone(serial: str, zone: str, client: AdbClient | None = None) -> dict:
    """Set the phone's single timezone, refusing one that any account on it does not match."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    zone = validate_timezone(zone)
    wanted = utc_offset(zone)
    # With one account at a time, the time is set again whenever another account opens.
    conflicts = [] if one_account_at_a_time(serial) else [
        account for account in account_timezones(serial)
        if account["timezone"] and utc_offset(account["timezone"]) != wanted]
    if conflicts:
        names = ", ".join(f"{account['name']} ({account['timezone']})" for account in conflicts)
        raise ValueError(f"Other accounts on this phone need a different time: {names}.")
    client = client or _client()
    client.set_timezone(serial, zone)
    state = client.timezone_state(serial)
    _update_health(serial, timezone=state)
    if state["zone"] != zone or state["auto"] is not False:
        raise AdbError(f"The phone kept {state['zone'] or 'its timezone'} instead of {zone}.")
    return state


# Who holds each phone ("post:<execution>", "warming:…", "comment:…", "setup:…", "maintenance:…") is
# kept by the durable reservation store, keyed by the phone's canonical identity.
phone_reservations.use_identity(canonical_serial)

JOB_ACTIVITY = {"post": "posting", "warming": "warming up", "comment": "commenting", "setup": "getting ready",
                "page_info": "filling Page info", "email": "updating email", "page_create": "creating a Page", "page_switch": "switching to a Page", "followers_check": "checking followers",
                "maintenance": "under maintenance"}


class PhoneBusy(AdbError):
    """A queued job holds the phone, so it can't switch users or take input until the job ends."""


class PhoneSwitching(AdbError):
    """Someone else is switching this phone's users right now; it frees up when that switch ends."""


class PhoneRooted(PhoneBusy):
    """ADB on the phone runs as root, so none of its Android users may be used until it is back to normal."""


ROOT_MESSAGE = ("ADB on this phone is running as root, so its accounts can't be used. Turn off Rooted debugging "
                "in Developer options (or reconnect the phone after a backup), then try again.")


def adb_root_active(serial: str, client: AdbClient | None = None) -> bool:
    """True while the phone's adbd runs as root. A phone that can't be asked is not treated as rooted:
    whatever was about to use it fails on its own."""
    try:
        return "uid=0(root)" in (client or _client()).shell(canonical_serial(serial), "id")
    except AdbError:
        return False


# After a job's claim finds ADB running as root, the queue leaves that phone alone this long, then lets the
# next claim ask again. Root only comes on through Phone Manager (which holds the phone's reservation the
# whole time) or by hand with the queue stopped, so nothing asks the phone about root except a claim.
_ROOT_CACHE_S = 60.0
_root_cache: dict[str, tuple[float, bool]] = {}


def _check_root(serial: str, client: AdbClient | None = None) -> bool:
    """Asks the phone (one `id`) and remembers the answer for `phone_rooted`."""
    rooted = adb_root_active(serial, client)
    _root_cache[canonical_serial(serial)] = (time.monotonic(), rooted)
    return rooted


def phone_rooted(serial: str | None) -> bool:
    """Whether the last real root check (a job's claim, a switch) found ADB running as root, within the
    last minute. Never asks the phone: the scheduler and the queue's wait reasons call this for every
    waiting item. `hold_for_job` and `ensure_not_rooted` always ask, so the rule itself never relies on it."""
    serial = canonical_serial(serial or "")
    if not serial:
        return False
    cached = _root_cache.get(serial)
    return bool(cached and cached[1] and time.monotonic() - cached[0] < _ROOT_CACHE_S)


STARTING_MESSAGE = "The phone is still starting up (it restarted); the job waits until it is ready"
# After a restart the phone needs a while past "booted" before every user's proxy is up: a job that starts
# sooner can find traffic leaving on the phone's own IP. Jobs wait this long after the phone booted, or
# after a claim last found it still starting (a restart of Android alone keeps the boot clock running).
STARTUP_SETTLE_S = 120.0
_STARTING_CACHE_S = 30.0
_starting_cache: dict[str, tuple[float, bool]] = {}
_starting_seen: dict[str, float] = {}


def phone_startup_state(serial: str, client: AdbClient | None = None) -> dict | None:
    """The phone's answer to `STARTUP_COMMAND`, or None when it can't be asked (whatever was about
    to use it then fails or waits on its own)."""
    try:
        return parse_startup_state((client or _client()).shell(canonical_serial(serial), STARTUP_COMMAND))
    except AdbError:
        return None


def _check_starting(serial: str, client: AdbClient | None = None) -> bool:
    """Asks the phone whether it is still starting (or only just started) and remembers the answer
    for `phone_starting`. Android refuses user switches until the owner user is unlocked, and lists
    no users while it starts, so a job claimed then fails part-way instead of waiting."""
    serial = canonical_serial(serial)
    state = phone_startup_state(serial, client)
    now = time.monotonic()
    if state and state["starting"]:
        _starting_seen[serial] = now
    seen = _starting_seen.get(serial)
    uptime = state["uptime_s"] if state else None
    starting = bool(state and (state["starting"] or (uptime is not None and uptime < STARTUP_SETTLE_S)
                               or (seen is not None and now - seen < STARTUP_SETTLE_S)))
    _starting_cache[serial] = (now, starting)
    return starting


def phone_starting(serial: str | None) -> bool:
    """Whether the last claim found the phone still starting, within the last half minute. Never asks
    the phone: the scheduler and the queue's wait reasons call this for every waiting item."""
    serial = canonical_serial(serial or "")
    if not serial:
        return False
    cached = _starting_cache.get(serial)
    return bool(cached and cached[1] and time.monotonic() - cached[0] < _STARTING_CACHE_S)


OFFLINE_MESSAGE = ("The phone is not connected; the job waits for it, and is skipped if the phone is still away "
                   "when the rest of the batch is done")
_OFFLINE_CACHE_S = 10.0
_offline_cache: dict[str, tuple[float, bool]] = {}
# When each phone was first seen disconnected (monotonic); a phone seen connected leaves it.
_offline_since: dict[str, float] = {}
# One `adb devices` answers the connection check for every phone, shared for a few seconds.
_LISTING_CACHE_S = 5.0
_listing: tuple[float, list] | None = None
_listing_lock = threading.Lock()


def _note_connection(serial: str, offline: bool, now: float | None = None) -> None:
    if offline:
        _offline_since.setdefault(serial, time.monotonic() if now is None else now)
    else:
        _offline_since.pop(serial, None)


def _list_phones(client) -> list:
    """Every phone ADB lists, by its hardware serial, from one `adb devices -l`. Only a wireless name
    this PC doesn't know yet needs the full listing, which asks each phone for its serial."""
    known = load_store()["devices"]
    raw_devices = getattr(client, "raw_devices", None)
    if raw_devices is None:
        return client.devices()
    listed = []
    for device in raw_devices():
        endpoint = device["serial"]
        identity = canonical_serial(endpoint, devices=known)
        if identity == endpoint and endpoint not in known:
            identity = wifi_endpoint_serial(endpoint) or endpoint
            if device["state"] == "device" and identity == endpoint and device.get("connection") == "wifi":
                return client.devices()
        listed.append({**device, "serial": identity})
    return listed


def _recent_devices() -> list:
    global _listing
    with _listing_lock:  # callers at the same moment wait for one listing and share it
        if _listing is not None and time.monotonic() - _listing[0] < _LISTING_CACHE_S:
            return _listing[1]
        devices = _list_phones(_client())
        now = time.monotonic()
        _listing = (now, devices)
        ready = {device["serial"] for device in devices if device["state"] == "device"}
        for serial in load_store()["devices"]:
            _note_connection(serial, serial not in ready, now)
        return devices


def phone_connected_now(serial: str, client: AdbClient | None = None) -> bool | None:
    """Whether ADB lists the phone as ready ("device"); None when ADB itself can't be asked."""
    known = load_store()["devices"]  # read once, not once per listed phone
    serial = canonical_serial(serial, devices=known)
    try:
        devices = client.devices() if client else _recent_devices()
    except Exception:  # no ADB here, or a client that can't list phones: nothing to wait for
        return None
    return any(canonical_serial(device["serial"], devices=known) == serial and device["state"] == "device"
               for device in devices)


def phone_offline(serial: str | None) -> bool:
    """The phone is unplugged or not authorised (ADB answers, but not for it), remembered for a few seconds.
    Its queued jobs wait instead of failing on the first adb call. ADB itself not answering is not offline."""
    serial = canonical_serial(serial or "")
    if not serial:
        return False
    now = time.monotonic()
    cached = _offline_cache.get(serial)
    if cached and now - cached[0] < _OFFLINE_CACHE_S:
        return cached[1]
    connected = phone_connected_now(serial)
    offline = connected is False
    if connected is not None:
        _note_connection(serial, offline, now)
    _offline_cache[serial] = (now, offline)
    return offline


def offline_for_s(serial: str | None) -> float:
    """How long the phone has been seen disconnected without a break; 0 when it is connected or unknown."""
    serial = canonical_serial(serial or "")
    if not serial or not phone_offline(serial):
        return 0.0
    since = _offline_since.get(serial)
    return max(0.0, time.monotonic() - since) if since is not None else 0.0


def ensure_not_rooted(serial: str, client: AdbClient | None = None) -> None:
    """The rule: no Android user is used while ADB runs as root."""
    if _check_root(serial, client):
        raise PhoneRooted(ROOT_MESSAGE)


def _switching(serial: str) -> bool:
    """True while someone holds this phone's switch lock (call with `_store_lock` held)."""
    return any(lock.locked() for key, lock in _switch_locks.items() if canonical_serial(key) == serial)


def hold_for_job(serial: str, holder: str, profile_id: str | None = None) -> bool:
    """Reserves the phone for one queued job; False when another job has it, someone is switching
    its users by hand, ADB runs as root, the phone is not connected or is still starting up, so the
    job waits instead of failing part-way."""
    serial = canonical_serial(serial)
    connected = phone_connected_now(serial)
    if connected is False:
        _offline_cache[serial] = (time.monotonic(), True)
        _note_connection(serial, True)
        return False
    _offline_cache.pop(serial, None)
    if connected:
        _note_connection(serial, False)
    if _check_root(serial):  # the one root check a queued job gets, always asked
        return False
    if _check_starting(serial):  # a phone that just restarted: wait, don't fail on the first switch
        return False
    with _store_lock:
        if _switching(serial):
            return False
        acquired, _ = phone_reservations.acquire(serial, holder, profile_id=profile_id)
        return acquired


def hold_for_maintenance(serial: str, holder: str, attempt_id: str | None = None, *, on_acquired=None) -> tuple[bool, dict]:
    """Reserves the phone for a maintenance operation. Unlike a queued job's hold, an interrupted
    one keeps the phone until someone checks it. Returns (acquired, the reservation holding it)."""
    serial = canonical_serial(serial)
    with _store_lock, transaction_for("accounts", phone_reservations.RESERVATIONS_FILE):
        if _switching(serial):
            return False, {"holder": "switching", "phone": serial}
        acquired, record = phone_reservations.acquire(serial, holder, recovery=phone_reservations.REVIEW, attempt_id=attempt_id)
        if acquired and on_acquired is not None:
            on_acquired()
        return acquired, record


def release_job(serial: str, holder: str | None = None) -> None:
    """Releases the phone; with `holder`, only when that job still holds it."""
    phone_reservations.release(serial, holder)


def attach_job_process(serial: str, holder: str, pid: int) -> None:
    """Records the job's runner process, so a restarted backend keeps the phone while it lives."""
    phone_reservations.attach_process(serial, holder, pid)


def job_on(serial: str) -> str | None:
    record = phone_reservations.holder(serial)
    return record["holder"] if record else None


def job_account(serial: str) -> dict | None:
    """The account the phone's queued job runs for ({profile_id, name, runtime}), when known."""
    record = phone_reservations.holder(serial)
    profile_id = record.get("profile_id") if record else None
    if not profile_id:
        return None
    return next((link for link in linked_profiles() if link["profile_id"] == profile_id), None)


def busy_message(serial: str) -> str:
    """Names what holds the phone, e.g. "This phone is posting for P6_2. …"."""
    holder = job_on(serial) or ""
    activity = JOB_ACTIVITY.get(holder.split(":", 1)[0], "running a queued job")
    account = job_account(serial)
    who = f" for {account['name']}" if account else ""
    return f"This phone is {activity}{who}. The screen opens when it finishes."


def view_only_message(serial: str) -> str:
    holder = job_on(serial) or ""
    activity = JOB_ACTIVITY.get(holder.split(":", 1)[0], "running a queued job")
    account = job_account(serial)
    who = f" for {account['name']}" if account else ""
    return f"{activity[:1].upper()}{activity[1:]}{who}. View only until it finishes."


def watch_job(serial: str, user_id: int) -> bool:
    """True when a queued job holds the phone and runs for Android user N, or N is the user on
    screen, so a viewer of N can watch it without switching or touching anything."""
    serial = canonical_serial(serial)
    if job_on(serial) is None:
        return False
    account = job_account(serial)
    if account:
        return account["runtime"].get("android_user_id") == user_id
    return _client().current_user(serial) == user_id


@contextmanager
def phone_lock(serial: str, job: bool = False):
    """One switch at a time per phone: only the user on screen can be seen and controlled. While a
    queued job holds the phone, only that job (`job=True`) may switch it."""
    serial = canonical_serial(serial)
    ensure_not_rooted(serial)
    # The job check and taking the switch lock happen together under `_store_lock`, where
    # `hold_for_job` also reserves, so a job can't take the phone in between.
    with _store_lock:
        held = not job and job_on(serial) is not None
        if not held:
            aliases = [lock for key, lock in _switch_locks.items() if canonical_serial(key) == serial]
            lock = next((lock for lock in aliases if lock.locked()), aliases[0] if aliases else threading.Lock())
            _switch_locks[serial] = lock
            switching = not lock.acquire(blocking=False)
    if held:
        raise PhoneBusy(busy_message(serial))
    if switching:
        raise PhoneSwitching("This phone is already switching users. Wait for it to finish.")
    _switch_steps[serial] = "Switching users…"
    try:
        yield
    finally:
        _switch_steps.pop(serial, None)
        lock.release()
        _note_current_user(serial)  # a switch changes the user on screen


def note_step(serial: str, message: str) -> None:
    """Records the step the phone's running switch has reached (hold `phone_lock`)."""
    serial = canonical_serial(serial)
    if serial in _switch_steps:
        _switch_steps[serial] = message


def switch_step(serial: str) -> str | None:
    """The step the phone's running switch has reached, or None once nobody is switching it."""
    serial = canonical_serial(serial)
    with _store_lock:
        return _switch_steps.get(serial) if _switching(serial) else None


def switch_and_wait(client: AdbClient, serial: str, user_id: int,
                    progress: Callable[[str], None] | None = None) -> dict:
    """Switches, then wakes the screen and dismisses a swipe lock until the user is ready; the user it left
    is then stopped (not the main user). Hold `phone_lock`.

    `progress` hears each step, so a viewer can say what the phone is waiting for."""
    def report(message: str) -> None:
        note_step(serial, message)
        if progress:
            progress(message)
    left = client.current_user(serial)
    if left != user_id:  # switching to the user on screen would only replay the switch
        report("Switching the phone to this user…")
        client.switch_user(serial, user_id)
    deadline = time.monotonic() + SWITCH_READY_TIMEOUT_S
    last_reason = None
    while True:
        state = user_readiness(client, serial, user_id)
        if state["ready"]:
            if user_id != CONTROL_USER_ID:
                # Opening live view also switches users, without running account setup first.
                report("Finishing the Android user’s setup…")
                complete_android_user_setup(client, serial, user_id)
            if left not in (None, CONTROL_USER_ID, user_id):
                # Every switch stops the user it left: to the main user and from one account to another.
                state = {**state, **_stop_left_user(client, serial, left, report)}
            return state
        if time.monotonic() >= deadline:
            return state
        step = _waiting_step(state, user_id)
        if step != last_reason:
            last_reason = step
            report(step)
        if state["current_user"] == user_id and state["running"]:
            if state["screen_awake"] is False:
                client.wake_screen(serial)
            elif state["lock_screen_showing"]:
                client.dismiss_lock_screen(serial)
        time.sleep(SWITCH_POLL_S)


def _waiting_step(state: dict, user_id: int) -> str:
    """What a not-yet-ready switch is waiting on, worded as progress rather than as a failure."""
    if state["current_user"] != user_id or not state["running"]:
        return "Starting the Android user…"
    if state["screen_awake"] is False:
        return "Waking the phone’s screen…"
    if state["lock_screen_showing"]:
        return "Dismissing the lock screen…"
    return "Waiting for the phone…"


def switch_user(serial: str, user_id: int, progress: Callable[[str], None] | None = None) -> dict:
    validate_serial(serial)
    serial = canonical_serial(serial)
    client = _client()
    if user_id not in {user.user_id for user in client.users(serial)}:
        raise DeviceNotFound("This Android user does not exist on the phone")
    link = _profile_for(linked_profiles(), serial, user_id, client.user_serials(serial).get(user_id))
    if link:
        from backend.services import android_network
        opened = (android_network.open_account(link["profile_id"], progress=progress) if progress
                  else android_network.open_account(link["profile_id"]))
        return {**opened["switch"], "ready": opened["ready"], "reason": opened["reason"]}
    with phone_lock(serial):
        return switch_and_wait(client, serial, user_id, progress)


def _stop_left_user(client: AdbClient, serial: str, user_id: int,
                    progress: Callable[[str], None] | None = None) -> dict:
    """The user a switch left is stopped, or Android keeps it running in the background, its Facebook
    still going through its proxy. Android can stop it only once it is off the screen, so this runs
    after the switch. The main user is never stopped."""
    (progress or (lambda _message: None))("Stopping the account you left…")
    try:
        client.stop_user(serial, user_id)
    except AdbError as exc:
        return {"stopped_user": None, "stop_error": f"User {user_id} kept running in the background: {exc}"[:300]}
    return {"stopped_user": user_id, "stop_error": None}


def show_if_on_screen(serial: str, user_id: int) -> bool:
    """True when user N is already the phone's user on screen; its screen is then woken and a swipe
    lock dismissed. A viewer of that user needs no switch, so the account opening's checks, which ran
    when it was put on screen, are not repeated. Refused while a job or a switch holds the phone."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    client = _client()
    with phone_lock(serial):
        if client.current_user(serial) != user_id:
            return False
        if not next((user.running for user in client.users(serial) if user.user_id == user_id), False):
            return False
        if client.screen_awake(serial) is False:
            client.wake_screen(serial)
        elif client.lock_screen_showing(serial):
            client.dismiss_lock_screen(serial)
        return True


def running_users(serial: str) -> dict:
    """Which Android users run right now, read live from the phone (the scan's list can be old), and
    which one is on screen. Only reads, so it works while a job holds the phone."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    client = _client()
    return {"current_user": client.current_user(serial),
            "running": sorted(user.user_id for user in client.users(serial) if user.running)}


def stop_all_users(serial: str) -> dict:
    """Stops every Android user but the main one, so no account runs in the background. Android can't
    stop the user on screen, so the phone first switches to the main user (which holds no account).
    Refused while a queued job, a maintenance job or a user switch holds the phone, or ADB runs as root."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    client = _client()
    with phone_lock(serial):
        switched = False
        if client.current_user(serial) != CONTROL_USER_ID:
            client.switch_user(serial, CONTROL_USER_ID)
            switched = True
            deadline = time.monotonic() + SWITCH_READY_TIMEOUT_S
            while client.current_user(serial) != CONTROL_USER_ID:
                if time.monotonic() >= deadline:
                    raise AdbError("The phone didn't switch to its main user, so its other users were left running.")
                time.sleep(SWITCH_POLL_S)
        stopped, failed = [], []
        for user in client.users(serial):
            if not user.running or user.user_id == CONTROL_USER_ID:
                continue
            try:
                client.stop_user(serial, user.user_id)
                stopped.append(user.user_id)
            except AdbError as exc:
                failed.append({"user_id": user.user_id, "error": str(exc)[:300]})
    return {"switched_to_main": switched, "stopped": stopped, "failed": failed}


def restart_phone(serial: str) -> None:
    """Restarts the phone, unless a queued job or a user switch is using it."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    with phone_lock(serial):
        _client().reboot(serial)


def one_account_at_a_time(serial: str) -> bool:
    """On (the default): opening an account stops the phone's other users and sets the phone's
    time to that account's proxy, so no account runs in the background on the wrong time."""
    return bool((load_store()["devices"].get(canonical_serial(serial)) or {}).get("one_account_at_a_time", True))


def switch_from_app_only(serial: str) -> bool:
    """On (the default): the phone's own user switcher is hidden, so accounts change only through
    the app's safe flow. Someone holding the phone could still turn it back on in Settings."""
    return bool((load_store()["devices"].get(canonical_serial(serial)) or {}).get("switch_from_app_only", True))


def _migrate_auto_warming(store: dict[str, Any]) -> bool:
    """Auto warming used to be one switch for everything. The first time it is per device, every phone
    already known starts with that switch's value; a phone added later starts off."""
    if store.get("auto_warming_per_device"):
        return False
    from backend.services.resource_service import settings_manager  # the PC's switch, once everyone's
    legacy = settings_manager.auto_warming
    for record in store["devices"].values():
        record.setdefault("auto_warming", legacy)
    store["auto_warming_per_device"] = True
    return True


def _ensure_auto_warming_migrated() -> dict[str, Any]:
    with _store_lock:
        store = load_store()
        if _migrate_auto_warming(store):
            _save_store(store)
        return store


def auto_warming_on(serial: str | None) -> bool:
    """Auto warming may visit this phone's accounts. Off (the default for a new phone): none are visited."""
    store = _ensure_auto_warming_migrated()
    return bool(serial) and (store["devices"].get(canonical_serial(serial)) or {}).get("auto_warming") is True


def auto_warming_phones() -> dict[str, dict]:
    """Every known phone's serial with its label and Auto warming switch."""
    store = _ensure_auto_warming_migrated()
    return {serial: {"label": record.get("label") or serial, "enabled": record.get("auto_warming") is True}
            for serial, record in store["devices"].items()}


def follows_active_hours(serial: str) -> bool:
    """On (the default): this phone's scheduled posts wait for each account's active hours. Off: they
    start at their scheduled time."""
    return bool((load_store()["devices"].get(canonical_serial(serial)) or {}).get("active_hours", True))


def update_device_settings(serial: str, one_at_a_time: bool | None = None, app_only: bool | None = None,
                           active_hours: bool | None = None, auto_warming: bool | None = None) -> dict:
    """Turning Auto warming off stops new visits; one already running finishes by itself."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    _ensure_auto_warming_migrated()
    with _store_lock:
        store = load_store()
        if serial not in store["devices"]:
            raise DeviceNotFound("Device not found")
        if one_at_a_time is not None:
            store["devices"][serial]["one_account_at_a_time"] = bool(one_at_a_time)
        if active_hours is not None:
            store["devices"][serial]["active_hours"] = bool(active_hours)
        if auto_warming is not None:
            store["devices"][serial]["auto_warming"] = bool(auto_warming)
        if app_only is not None:
            # Applied before saving, so a disconnected phone keeps its old setting and the error shows.
            _client().set_user_switcher(serial, not app_only)
            store["devices"][serial]["switch_from_app_only"] = bool(app_only)
        _save_store(store)
        return store["devices"][serial]


def _reserved_network(proxy: dict | None) -> dict:
    if not proxy:
        return {"mode": "direct", "proxy_id": None, "proxy_type": "socks5", "proxy_host": "",
                "proxy_port": None, "proxy_user": "", "proxy_pass": ""}
    return {"mode": "pool", "proxy_id": proxy["id"], "proxy_type": proxy.get("type") or "socks5",
            "proxy_host": proxy["host"], "proxy_port": int(proxy["port"]),
            "proxy_user": proxy.get("username") or "", "proxy_pass": proxy.get("password") or ""}


def _android_profile(profile_id: str, name: str, group: str, serial: str, user: dict,
                     proxy: dict | None = None) -> dict:
    requested = resolve_requested_environment(
        {"screen_resolution": "1920x1080", "timezone_policy": "host", "language": "en-US",
         "user_agent_policy": "browser_default", "user_agent": None, "rendering_mode": "host_gpu"},
        network_mode="direct", require_timezone_confirmation=False,
    )
    now = utc_now()
    return {
        "schema_version": PROFILE_SCHEMA_VERSION, "configuration_revision": 1,
        "id": profile_id, "name": name, "group": group, "status": "stopped",
        "created_at": now, "updated_at": now,
        "runtime": {
            "kind": ANDROID_RUNTIME, "device_serial": serial,
            "android_user_id": user["user_id"], "android_user_serial": user.get("user_serial"),
            "android_user_name": user.get("name"),
        },
        # The proxy is only reserved: the phone's own network is used until the companion app
        # tunnels through it, which `android_network.status` reports.
        "network": _reserved_network(proxy),
        "android_network": {"status": "not_set_up"},
        "requested_environment": requested,
        "effective_environment": None, "observed_environment": None,
        "restart_required": False,
        "resources": dict(DEFAULT_RESOURCE_LIMITS), "effective_resources": None,
        "behavior_mode": "medium", "behavior_seed": secrets.randbits(63) or 1,
        "automation": {"reel_template": "auto", "enabled": False, "reason": AUTOMATION_UNAVAILABLE},
        "fingerprint": compatibility_fingerprint(requested),
        "container": {"id": None, "vnc_port": None, "ws_port": None, "volume_path": None},
        "account": {
            "platform": "facebook", "email": "", "notes": "",
            "warming_start_date": None, "warming_complete": False,
            "warming_week": 1, "posts_today": 0, "last_post_date": None,
        },
    }


def set_reserved_proxy(profile_id: str, proxy: dict | None) -> bool:
    """Records which pool proxy a phone account has reserved (None: none). The pool's own holder
    list is changed by `proxy_service`; this keeps the account's config in step with it."""
    def change(config):
        config["network"] = _reserved_network(proxy)
        config["updated_at"] = utc_now()
    return _update_account(profile_id, change)


def _prepare_lineage_home(client: AdbClient, serial: str, user_id: int, wizard_visible: bool) -> None:
    user = ("--user", str(user_id))
    # Include Direct Boot-aware and unaware activities so a stopped user exposes its launcher.
    resolve_home = ("cmd", "package", "resolve-activity", "--components",
                    "--query-flags", DIRECT_BOOT_MATCH_FLAGS, *user, *HOME_INTENT)
    if client.shell(serial, *resolve_home).strip().split("/", 1)[0] != LINEAGE_SETUP_WIZARD:
        return
    if client.shell(serial, *resolve_home, "-n", QUICKSTEP_LAUNCHER).strip() != QUICKSTEP_LAUNCHER:
        raise AdbError("The LineageOS setup wizard is still Home, and Quickstep is unavailable for this user.")

    ensure_not_rooted(serial, client)
    # The setup flag alone leaves LineageOS's wizard registered as Home. Shell can
    # disable the package for this user, but cannot disable an individual component.
    client.shell(serial, "pm", "disable-user", *user, LINEAGE_SETUP_WIZARD)
    try:
        if client.shell(serial, *resolve_home).strip() != QUICKSTEP_LAUNCHER:
            raise AdbError("Android did not resolve Home to Quickstep after disabling the LineageOS wizard.")
    except AdbError:
        client.shell(serial, "pm", "enable", *user, LINEAGE_SETUP_WIZARD)
        raise

    if wizard_visible and client.current_user(serial) == user_id:
        client.shell(serial, "am", "start", *user, *HOME_INTENT, "-n", QUICKSTEP_LAUNCHER)


def complete_android_user_setup(client: AdbClient, serial: str, user_id: int, *,
                                prepare_lineage_home: bool = False) -> None:
    """Skip a secondary user's welcome wizard, including one already on screen."""
    if user_id == CONTROL_USER_ID:
        raise AdbError("The phone owner's setup cannot be skipped by account setup.")
    client.put_setting(serial, "secure", "user_setup_complete", "1", user_id)
    if client.setting(serial, "secure", "user_setup_complete", user_id) != "1":
        raise AdbError("Android did not keep the setup-complete flag.")
    focus = (client.focused_window(serial) or "") if client.current_user(serial) == user_id else ""
    package = focus.split("/", 1)[0]
    if package == LINEAGE_SETUP_WIZARD or (
        prepare_lineage_home and client.package_installed(serial, user_id, LINEAGE_SETUP_WIZARD)
    ):
        _prepare_lineage_home(client, serial, user_id, wizard_visible=package == LINEAGE_SETUP_WIZARD)
    if package in ("com.google.android.setupwizard", "com.android.setupwizard"):
        # The flag prevents future welcome screens but does not close an existing activity.
        client.shell(serial, "am", "force-stop", "--user", str(user_id), package)
        client.shell(serial, "input", "keyevent", "3")


def create_android_user(serial: str, name: str) -> dict:
    """Creates an account user, skips its Android welcome wizard, and rescans the phone."""
    from backend.services import android_ownership  # imports this module
    validate_serial(serial)
    serial = canonical_serial(serial)
    name = name.strip()
    if not name or len(name) > 40:
        raise ValueError("The Android user's name must be 1-40 characters")
    client = _client()
    android_ownership.ensure_primary(serial, client)
    with phone_lock(serial):
        # The phone reports its own creation limit; the visible user switcher may allow fewer users.
        user_id = client.create_user(serial, name)
        scan = scan_device(serial)
        user = next((row for row in scan["last_scan"]["users"] if row["user_id"] == user_id), None)
        if not user:
            raise AdbError("The new Android user did not appear on the phone.")
        if user_id == CONTROL_USER_ID:
            raise AdbError("The phone returned its control user instead of a new Android user.")
        try:
            complete_android_user_setup(client, serial, user_id, prepare_lineage_home=True)
        except (AdbError, PhoneRooted) as exc:
            # The scan already saved the new user. A retry should use it instead of making a duplicate.
            raise AdbError(f"Android user {user_id} was created, but its welcome setup could not be skipped. "
                           f"Use the existing user and finish its setup on the phone. {exc}") from exc
        return user


# Set in `account` while the account's name is only a stand-in: the Facebook name replaces it once
# the phone shows who is logged in. Renaming the account clears it.
NAME_FROM_FACEBOOK = "name_from_facebook"


def _facebook_name(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value and len(value) <= 120 and not any(ord(char) < 32 for char in value) else None


def import_user(serial: str, user_id: int, name: str = "", group: str = "", proxy_id: str | None = None,
                profile_id: str | None = None, *, auto_proxy: bool = False, require_proxy: bool = False,
                share_identity: bool = False) -> dict:
    """Makes an account of an Android user. An empty `name` takes the Facebook name when it is
    known, else the Android user's name until the phone shows who is logged in. `auto_proxy`
    reserves a free phone proxy when no `proxy_id` is given. `require_proxy` also tries the pool
    and stops account creation if it cannot reserve a proxy.

    When the user's identity is already an account on another device, `share_identity` (the person
    confirmed) makes a second account for it, but only on that account's proxy, which it then shares
    whatever the per-proxy limit. On the same phone it is always refused."""
    validate_serial(serial)
    serial = canonical_serial(serial)
    name = name.strip()
    if len(name) > 120:
        raise ValueError("Account name must be at most 120 characters")
    if user_id == CONTROL_USER_ID:
        raise ValueError("The phone owner (user 0) is the control user and cannot hold an account.")
    store = load_store()
    scan = (store["devices"].get(serial) or {}).get("last_scan")
    if not scan:
        raise DeviceNotFound("Scan the phone before importing its users.")
    user = next((row for row in scan["users"] if row["user_id"] == user_id), None)
    if not user:
        raise DeviceNotFound("This Android user was not found in the last scan. Scan the phone again.")
    with creation_lock():
        if _profile_for(linked_profiles(), serial, user_id, user.get("user_serial")):
            raise ValueError("This Android user is already linked to an account.")
        # One Facebook identity is one account: a user known to hold an identity that another
        # account already is can't become a second account.
        seen = _identity_source(serial, user_id, user.get("user_serial")) if _identity_source else None
        uid, facebook_name = (seen.get("uid"), _facebook_name(seen.get("name"))) if isinstance(seen, dict) else (seen, None)
        owner = uid and identity_owner(uid)
        shared_with = None
        if owner:
            same_phone = _owner_device(owner["profile_id"]) == serial
            owner_proxy = None if same_phone else _owner_proxy(owner["profile_id"])
            if same_phone:
                raise IdentityTaken(f"This user's Facebook identity is already the account \"{owner['name']}\" on this "
                                    "phone. A phone holds each Facebook account once.", owner, None, False)
            if not owner_proxy:
                raise IdentityTaken(f"This user's Facebook identity is already the account \"{owner['name']}\", which has "
                                    "no proxy from the pool to share. Give it one, or retire it first.", owner, None, False)
            if not share_identity or proxy_id != owner_proxy["id"]:
                raise IdentityTaken(f"This user's Facebook identity is already the account \"{owner['name']}\". A second "
                                    f"account for it may only use the same proxy ({owner_proxy['label']}).",
                                    owner, owner_proxy, True)
            shared_with = owner["profile_id"]
        # An account read from the phone keeps its ID, so it is the same account on every PC.
        if not profile_id or (PROFILES_DIR / profile_id).exists():
            profile_id, _, _ = allocate_profile_identity(PROFILES_DIR)
        profile_dir = PROFILES_DIR / profile_id
        # The pool refuses a proxy already serving as many accounts as the per-proxy limit allows.
        proxy = (proxy_service.assign_proxy_by_id(profile_id, proxy_id, surface="phone", beside=shared_with) if proxy_id
                 else proxy_service.assign_proxy(profile_id, surface="phone") if auto_proxy or require_proxy else None)
        if require_proxy and proxy is None:
            raise PhoneProxyUnavailable("No eligible phone proxy has room. Add or free up a phone proxy on the Proxies page, then retry.")
        try:
            stand_in = not name and not facebook_name
            profile = _android_profile(profile_id, name or facebook_name or user.get("name") or f"User {user_id}",
                                       group.strip(), serial, user, proxy)
            if uid:
                from backend.modules.phone_manager import library  # imports nothing of this app
                profile.setdefault("account", {})["facebook_uid"] = uid
                # A new account for a known identity starts with the note kept about it.
                profile["account"]["notes"] = library.identity_notes(uid)
            if shared_with:
                profile.setdefault("account", {})["shares_identity_with"] = shared_with
            if stand_in:
                profile.setdefault("account", {})[NAME_FROM_FACEBOOK] = True
            profile_dir.mkdir(parents=True, exist_ok=False)
            account_store.write(profile_dir, profile)
        except Exception:
            if proxy:
                proxy_service.release_proxy(profile_id)
            raise
    return profile
