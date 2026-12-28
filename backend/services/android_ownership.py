"""Which PC manages a phone, and moving phones between PCs.

The phone is the source of truth: each Android user's companion app keeps its account's details
and proxy, and a small file on the phone names the primary PC. The primary PC set the phone up
and may change it. Any other PC is secondary: it reads the accounts from the phone and uses them,
but changes nothing until it is made primary. One PC is connected to a phone at a time.

The optional 4-digit PIN is checked by the companion app before it exports a proxy password. It
guards against mistakes, not against someone with ADB access to the phone.
"""
from __future__ import annotations

import json
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from backend.config import DATA_DIR, PROFILES_DIR
from backend.db import settings as settings_store
from backend.db.runtime import database_for
from backend.services import account_activity, account_hold, android_devices, android_network, proxy_address, proxy_service, proxy_sources
from backend.services.adb_client import AdbClient, AdbError
from backend.services.android_devices import CONTROL_USER_ID, DeviceNotFound, _client
from backend.services.android_network import AGENT_PACKAGE, STATUS_TIMEOUT_S, AgentRefused, agent_call
from backend.services.profile_service import atomic_write_json, utc_now
from backend.stores import accounts as account_store
from backend.stores import proxy_operations, sql_proxies

IDENTITY_FILE = DATA_DIR / "pc_identity.json"
PHONE_FILE = "/data/local/tmp/isolatedbrowser/phone.json"
# try_config waits up to 30 s for a reply through the new proxy.
TRY_TIMEOUT_S = 60.0
PIN_RE = re.compile(r"^\d{4}$")
_identity_lock = threading.Lock()


class WrongPin(ValueError):
    pass


def pc_identity() -> dict:
    """This install's stable ID and a readable name, written to phones this PC manages."""
    with _identity_lock:
        identity = settings_store.read(IDENTITY_FILE)
        if identity and identity.get("id"):
            return identity
        identity = {"id": uuid.uuid4().hex, "name": socket.gethostname() or "This PC"}
        if not settings_store.write(IDENTITY_FILE, identity):
            atomic_write_json(IDENTITY_FILE, identity)
        return identity


def read_phone(client: AdbClient, serial: str) -> dict:
    text = client.read_file(serial, PHONE_FILE)
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def write_phone(client: AdbClient, serial: str, **changes: Any) -> dict:
    phone = {**read_phone(client, serial), **changes, "updated_at": utc_now()}
    client.write_file(serial, PHONE_FILE, json.dumps(phone))
    return phone


def role_of(phone: dict) -> str:
    """primary (this PC), secondary (another PC is primary) or unclaimed."""
    primary = phone.get("primary_id")
    if not primary:
        return "unclaimed"
    return "primary" if primary == pc_identity()["id"] else "secondary"


def phone_role(client: AdbClient, serial: str) -> dict:
    phone = read_phone(client, serial)
    return {"role": role_of(phone), "primary_name": phone.get("primary_name")}


def ensure_primary(serial: str, client: AdbClient | None = None) -> None:
    """Changes are refused on a phone another PC manages. An unclaimed phone is claimed on setup."""
    state = phone_role(client or _client(), serial)
    if state["role"] == "secondary":
        raise ValueError(f"This phone is managed by {state['primary_name'] or 'another PC'}. "
                         "Make this PC primary to change it.")


def ensure_primary_offline_safe(serial: str) -> None:
    """Like `ensure_primary`, but an unplugged phone is judged by the role last seen."""
    try:
        ensure_primary(serial)
    except AdbError:
        saved = android_devices.load_store()["devices"].get(android_devices.canonical_serial(serial)) or {}
        if saved.get("role") == "secondary":
            raise ValueError(f"This phone is managed by {saved.get('primary_name') or 'another PC'}. "
                             "Make this PC primary to change it.") from None


def claim(client: AdbClient, serial: str) -> dict:
    identity = pc_identity()
    saved = android_devices.load_store()["devices"].get(android_devices.canonical_serial(serial)) or {}
    return write_phone(client, serial, primary_id=identity["id"], primary_name=identity["name"],
                       label=saved.get("label"),
                       one_account_at_a_time=saved.get("one_account_at_a_time", True),
                       switch_from_app_only=saved.get("switch_from_app_only", True))


def stored_pin(serial: str) -> str | None:
    return (android_devices.load_store()["devices"].get(android_devices.canonical_serial(serial)) or {}).get("pin")


def _store_pin(serial: str, pin: str | None) -> None:
    android_devices.update_device_record(serial, pin=pin)


# --- Reading accounts from the phone -------------------------------------------------------------

def _ensure_running(client: AdbClient, serial: str, user_id: int) -> bool:
    """Start a stopped user so its companion app can answer. True when it was started here."""
    running = next((user.running for user in client.users(serial) if user.user_id == user_id), False)
    if not running:
        client.start_user(serial, user_id)
    return not running


def _agent_installed(client: AdbClient, serial: str, user_id: int) -> bool:
    try:
        return client.package_installed(serial, user_id, AGENT_PACKAGE)
    except AdbError:
        return False


def read_user(client: AdbClient, serial: str, user_id: int, installed: bool | None = None) -> dict | None:
    """What the companion app in this user knows: its account and saved proxy (no password).
    None when the app is not installed (`installed`, when the caller already knows). A user
    stopped to read it is stopped again."""
    if user_id == CONTROL_USER_ID or not (_agent_installed(client, serial, user_id) if installed is None else installed):
        return None
    started = _ensure_running(client, serial, user_id)
    try:
        status = agent_call(client, serial, user_id, "status", STATUS_TIMEOUT_S)
    except AdbError as exc:
        return {"readable": False, "reason": str(exc)}
    finally:
        if started and client.current_user(serial) != user_id:
            try:
                client.stop_user(serial, user_id)
            except AdbError:
                pass
    return android_devices.agent_from_status(status)


def sync_details(profile_id: str) -> None:
    """Writes the account's details to its phone (primary PC only). Never the proxy."""
    config, runtime, proxy = android_network._account(profile_id)
    client = _client()
    serial, user_id = runtime["device_serial"], runtime["android_user_id"]
    ensure_primary(serial, client)
    checked = config.get("android_network") or {}
    agent_call(client, serial, user_id, "set_account", STATUS_TIMEOUT_S, {
        "profile_id": profile_id, "name": config.get("name") or "", "group": config.get("group") or "",
        "exit_ip": checked.get("exit_ip") or (proxy or {}).get("exit_ip"),
        "timezone": checked.get("exit_timezone") or (proxy or {}).get("timezone"),
    })
    try:
        android_devices.save_agent_status(serial, user_id, agent_call(client, serial, user_id, "status", STATUS_TIMEOUT_S))
    except AdbError:
        pass  # the details are on the phone; the Devices row catches up at the next scan


# Set on an account whose name or folder the phone has not taken yet: opening the account writes them.
DETAILS_PENDING = "android_details_pending"


def try_sync_details(profile_id: str) -> bool:
    """For renames and folder moves. The phone may be unplugged, or the account's Android user stopped
    (its companion app cannot answer then), so the account is marked and opening it writes them."""
    try:
        sync_details(profile_id)
        synced = True
    except (AdbError, ValueError, DeviceNotFound):
        synced = False
    _mark_details_pending(profile_id, not synced)
    return synced


def _mark_details_pending(profile_id: str, pending: bool) -> None:
    """Never raises: it runs while a job opens the account, and a folder must not stop a job."""
    profile_dir = PROFILES_DIR / profile_id
    with android_network._write_lock:
        try:
            config = account_store.read(profile_dir)
            if bool(config.get(DETAILS_PENDING)) == pending:
                return
            if pending:
                config[DETAILS_PENDING] = True
            else:
                config.pop(DETAILS_PENDING, None)
            account_store.write(profile_dir, config)
        except (OSError, ValueError):
            pass  # the account was deleted meanwhile, or the disk refused: the next rename or open tries again


def sync_details_in_background(profile_ids: list[str]) -> threading.Thread:
    """After a bulk folder move: the phones take the new folders one account at a time, off the request."""
    def run() -> None:
        for profile_id in profile_ids:
            try:
                try_sync_details(profile_id)
            except Exception:  # one account's surprise must not leave the others' phones without their folder
                _mark_details_pending(profile_id, True)
    thread = threading.Thread(target=run, name="android-details-sync", daemon=True)
    thread.start()
    return thread


# --- Importing on a secondary PC -----------------------------------------------------------------

def _free_profile_id(wanted: str | None) -> str | None:
    if wanted and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", wanted) and not (PROFILES_DIR / wanted).exists():
        return wanted
    return None


def _on_screen(config: dict) -> bool:
    """Whether this phone account's Android user is the one on screen now."""
    runtime = config.get("runtime") or {}
    try:
        return _client().current_user(runtime.get("device_serial")) == runtime.get("android_user_id")
    except (AdbError, ValueError):
        return False


def _link_proxy(profile_id: str, entry: dict, previous: dict | None = None, *, observe_screen=True) -> None:
    """Point the account's network at its reserved pool entry. Replacing a proxy (`previous`)
    starts the rest a person would need to get from the old proxy's place to the new one."""
    profile_dir = PROFILES_DIR / profile_id
    with android_network._write_lock:
        config = account_store.read(profile_dir)
        # A Direct account that already used Facebook moves from the phone's own place to the proxy's.
        was_direct_in_use = (android_network.is_direct(config) and
                             ((config.get("android_setup") or {}).get("steps", {}).get("login") or {}).get("status") == "passed")
        config["network"] = android_devices._reserved_network(entry)
        if (previous and previous.get("id") != entry.get("id")) or (previous is None and was_direct_in_use):
            pool = {entry.get("id"): entry, **({previous.get("id"): previous} if previous else {})}
            before = (account_hold.place_of({"mode": "pool", "proxy_id": previous.get("id")}, pool, previous.get("timezone"))
                      if previous else account_hold.place_of({"mode": "direct"}, pool,
                                                             (config.get("android_network") or {}).get("exit_timezone")))
            now = datetime.now(timezone.utc)
            account_hold.note_proxy_change(
                config, now, before,
                account_hold.place_of({"mode": "pool", "proxy_id": entry.get("id")}, pool, entry.get("timezone")),
                account_activity.last_active(profile_id, config, now,
                                             phone_on_screen=(lambda: _on_screen(config)) if observe_screen else None))
        account_store.write(profile_dir, config)


def import_from_phone(serial: str, user_id: int) -> dict:
    """Creates this PC's account for an Android user another PC set up, from the phone's details.

    Its proxy is matched in this PC's pool by host, port and username; with no match a
    placeholder without a password is reserved, so this PC never gives that proxy to another account.
    """
    client = _client()
    info = read_user(client, serial, user_id)
    if not info or not info.get("readable"):
        raise ValueError((info or {}).get("reason") or "This Android user has no companion app, so it was not set up by a PC.")
    account = info["account"]
    scan = (android_devices.load_store()["devices"].get(android_devices.canonical_serial(serial)) or {}).get("last_scan") or {}
    if not any(row.get("user_id") == user_id for row in scan.get("users", [])):
        android_devices.scan_device(serial)
    label = account.get("name") or f"User {user_id}"
    try:
        profile = android_devices.import_user(serial, user_id, label, account.get("group") or "",
                                              profile_id=_free_profile_id(account.get("profile_id")))
    except android_devices.IdentityTaken as exc:
        # Adding takes the phone's label as it is and offers no second account on a shared proxy,
        # so say what the user holds now rather than how the account form would go on.
        raise ValueError(
            f"User {user_id} is labelled \"{label}\" on the phone, but the Facebook account logged in on it is "
            f"already the account \"{exc.owner['name']}\". It was probably restored or logged in over. Restore "
            f"{label}'s backup into this user, or use Create account to decide what it becomes.") from exc
    proxy = info.get("proxy")
    if proxy:
        match = proxy_service.find_proxy(proxy["host"], proxy["port"], proxy["username"])
        entry = proxy_service.hold_phone_proxy(
            profile["id"], proxy["host"], proxy["port"], proxy["username"],
            (match or {}).get("password") or None, account.get("exit_ip"), account.get("timezone"))
        _link_proxy(profile["id"], entry)
    return profile


# --- Taking a phone over -------------------------------------------------------------------------

def _set_up_users(client: AdbClient, serial: str) -> list[tuple[int, dict]]:
    users = []
    for user in client.users(serial):
        info = read_user(client, serial, user.user_id)
        if info and info.get("readable") and (info["account"].get("profile_id") or info.get("proxy")):
            users.append((user.user_id, info))
    return users


def _local_profile(serial: str, user_id: int) -> str | None:
    link = next((link for link in android_devices.linked_profiles()
                 if link["runtime"].get("device_serial") == serial and link["runtime"].get("android_user_id") == user_id), None)
    return link["profile_id"] if link else None


def _with_user(client: AdbClient, serial: str, user_id: int, action):
    started = _ensure_running(client, serial, user_id)
    try:
        return action()
    finally:
        if started and client.current_user(serial) != user_id:
            try:
                client.stop_user(serial, user_id)
            except AdbError:
                pass


VPN_START_TIMEOUT_S = 20


def _wait_for_vpn(client: AdbClient, serial: str, user_id: int, timeout: float = VPN_START_TIMEOUT_S,
                  sleep=None, clock=None) -> None:
    """A user just started in the background answers within a second, and Android's always-on VPN
    comes up about two seconds later (Pixel 7 Pro, Android 17). Trying a proxy before that fails
    with "The VPN is not running in this Android user"."""
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    deadline = clock() + timeout
    while True:
        try:
            if agent_call(client, serial, user_id, "status", STATUS_TIMEOUT_S).get("service_running"):
                return
        except (AdbError, AgentRefused):
            pass  # The app may not answer until the user has finished starting.
        if clock() >= deadline:
            raise AdbError("The companion app's VPN didn't start in this Android user. Open the account on the "
                           "phone once, then try again.")
        sleep(1)


def _try_proxy(client: AdbClient, serial: str, user_id: int, entry: dict) -> dict:
    _wait_for_vpn(client, serial, user_id)
    return agent_call(client, serial, user_id, "try_config", TRY_TIMEOUT_S, _proxy_args(entry))


def _proxy_args(entry: dict) -> dict:
    """The proxy as the companion app takes it: a host name is sent as the IPv4 address it looks up to."""
    return {"host": proxy_address.phone_host(entry["host"]), "port": int(entry["port"]),
            "username": entry.get("username") or "", "password": entry.get("password") or ""}


def make_primary(serial: str, pin: str | None = None, forgot_pin: bool = False) -> dict:
    """Takes the phone over. With the PIN (or none set) every account's proxy is exported with its
    password. With `forgot_pin`, each proxy is matched in this PC's pool instead; an account whose
    proxy cannot be matched asks for another proxy (`replace_proxy`)."""
    if pin is not None and not PIN_RE.fullmatch(pin):
        raise ValueError("The PIN is 4 digits.")
    client = _client()
    with android_devices.phone_lock(serial):
        users = _set_up_users(client, serial)
        exports: dict[int, dict | None] = {}
        for user_id, _ in users:
            try:
                exports[user_id] = _with_user(client, serial, user_id, lambda uid=user_id: agent_call(
                    client, serial, uid, "export", STATUS_TIMEOUT_S, {"pin": pin or ""}))
            except AgentRefused as exc:
                if exc.code != "wrong_pin":
                    raise
                if not forgot_pin:
                    raise WrongPin("Wrong PIN." if pin else "This phone has a PIN. Enter it, or choose Forgot PIN.")
                exports[user_id] = None
        results = [_take_over_account(client, serial, user_id, info, exports[user_id]) for user_id, info in users]
        identity = pc_identity()
        write_phone(client, serial, primary_id=identity["id"], primary_name=identity["name"])
    # A PIN that opened every account is kept, so accounts added later get it too.
    _store_pin(serial, pin if pin and all(exports.values()) else None)
    android_devices.update_device_record(serial, role="primary")
    return {"role": "primary", "accounts": results}


def _take_over_account(client: AdbClient, serial: str, user_id: int, info: dict, export: dict | None) -> dict:
    profile_id = _local_profile(serial, user_id) or import_from_phone(serial, user_id)["id"]
    result = {"profile_id": profile_id, "user_id": user_id, "status": "ok", "reason": None}
    account = info["account"]
    if export and export.get("proxy"):
        full = export["proxy"]
        try:
            entry = proxy_service.hold_phone_proxy(profile_id, full["host"], full["port"], full.get("username") or "",
                                                   full.get("password") or "", account.get("exit_ip"), account.get("timezone"))
        except ValueError as exc:
            return {**result, "status": "needs_proxy", "reason": f"{exc} Choose another proxy for this account."}
        _link_proxy(profile_id, entry)
        return result
    proxy = info.get("proxy")
    if not proxy and not (export or {}).get("proxy"):
        return result  # A Direct account: the phone has no proxy for it, so there is none to take over.
    match = proxy_service.find_proxy(proxy["host"], proxy["port"], proxy["username"]) if proxy else None
    no_match = {**result, "status": "needs_proxy",
                "reason": "This PC's pool has no matching proxy. Choose a proxy for this account."}
    if not match or not match.get("password"):
        return no_match
    # Reserve the proxy before the phone switches to it. Phones are taken over in parallel, so a
    # check now and a reservation after the switch could hand one proxy to two accounts.
    previous = proxy_service.held_proxy_id(profile_id)
    try:
        entry = proxy_service.hold_phone_proxy(profile_id, match["host"], match["port"], match.get("username") or "",
                                               match["password"], account.get("exit_ip"), account.get("timezone"))
    except ValueError:
        return no_match
    try:
        same = _with_user(client, serial, user_id, lambda: agent_call(
            client, serial, user_id, "same_proxy", STATUS_TIMEOUT_S, _proxy_args(match)))
        applied = same.get("same") or _with_user(
            client, serial, user_id, lambda: _try_proxy(client, serial, user_id, match)).get("applied")
    except BaseException:
        proxy_service.restore_hold(profile_id, previous)
        raise
    if not applied:
        proxy_service.restore_hold(profile_id, previous)
        return {**result, "status": "needs_proxy",
                "reason": "This PC's version of the proxy did not work, so the phone kept its old one. Choose another proxy."}
    _link_proxy(profile_id, entry)
    # The PIN protected this proxy, which this PC now holds; clear it with proof of the proxy.
    try:
        _with_user(client, serial, user_id, lambda: agent_call(
            client, serial, user_id, "clear_pin", STATUS_TIMEOUT_S, {"proxy": _proxy_args(entry)}))
    except AdbError:
        pass
    return result


def replace_proxy(profile_id: str, proxy_id: str) -> dict:
    """Gives a phone account another pool proxy. The phone keeps it only if traffic gets through."""
    config, runtime, previous = android_network._account(profile_id)
    serial, user_id = runtime["device_serial"], runtime["android_user_id"]
    client = _client()
    ensure_primary(serial, client)
    entry = next((p for p in proxy_service.load_proxy_pool() if p.get("id") == proxy_id), None)
    if not entry:
        raise ValueError("Selected proxy does not exist")
    if not entry.get("password") and entry.get("held_by_phone"):
        raise ValueError("This PC doesn't have this proxy's password.")
    if not proxy_service.has_room(entry, profile_id):
        raise ValueError("Selected proxy already serves as many accounts as the limit per proxy allows.")
    if not proxy_sources.allowed_on(entry, "phone"):
        raise ValueError(proxy_sources.surface_message(entry, "phone"))
    if android_network.is_direct(config):
        return _direct_to_proxy(profile_id, proxy_id)
    if database := database_for("accounts", PROFILES_DIR):
        tried = _replace_phone_proxy(database, profile_id, proxy_id, previous, client, serial, user_id)
        if previous and previous.get("held_by_phone") and not previous.get("password") and previous["id"] != proxy_id:
            proxy_service.delete_proxy(previous["id"])
        return _switched(profile_id, tried)
    with android_devices.phone_lock(serial):
        tried = _with_user(client, serial, user_id, lambda: _try_proxy(client, serial, user_id, entry))
    if not tried.get("applied"):
        raise AdbError("Traffic didn't get through this proxy, so the phone kept its old one.")
    entry = proxy_service.assign_proxy_by_id(profile_id, proxy_id, surface="phone")
    _link_proxy(profile_id, entry, previous)
    # A placeholder only kept the old proxy from being given away; it can't be used without its password.
    if previous and previous.get("held_by_phone") and not previous.get("password") and previous["id"] != proxy_id:
        proxy_service.delete_proxy(previous["id"])
    return _switched(profile_id, tried)


def _switched(profile_id: str, tried: dict) -> dict:
    """Saves what the switch itself proved: traffic reached the internet through the new proxy, from
    this exit IP. The full check (DNS, exit country and time zone, IPv6) is the Verify button's, and
    opening the account runs it before anything uses the account. Running it here kept the person
    waiting on a slow proxy for up to a minute after the phone had already switched."""
    exit_info = tried.get("exit") or {}
    result = {"checked_at": utc_now(), "mode": "proxy", "status": "tunnel_on", "exit_ip": exit_info.get("ip"),
              "exit_timezone": None, "reason": "Switched to the new proxy; not fully checked yet."}
    android_network._save(profile_id, result)
    try_sync_details(profile_id)
    return result


def _replace_phone_proxy(database, profile_id, proxy_id, previous, client, serial, user_id):
    kind, operation = "proxy_move", uuid.uuid4().hex
    holder = f"{kind}:{operation}"
    intent = {"profile_id": profile_id, "proxy_id": proxy_id, "old_proxy_id": (previous or {}).get("id"),
              "phone": serial, "user_id": user_id}
    entry = proxy_service.pool_by_id().get(proxy_id)
    if not entry:
        raise AdbError("Selected proxy does not exist.")
    android_devices.ensure_not_rooted(serial)
    _settle_open_move(database, profile_id, serial)

    def reserve():
        if proxy_operations.open_phone_move(database, profile_id):
            raise AdbError("A previous proxy change requires review before trying another proxy.")
        sql_proxies.reserve(database, profile_id, proxy_id, proxy_service.limit_of(entry))
        proxy_operations.record(database, kind, operation, "intent", intent)

    acquired, _ = android_devices.hold_for_maintenance(serial, holder, operation, on_acquired=reserve)
    if not acquired:
        raise AdbError(android_devices.busy_message(serial))
    with android_devices.phone_lock(serial, job=True):
        proxy_operations.record(database, kind, operation, "external_running", intent)
        try:
            tried = _with_user(client, serial, user_id, lambda: _try_proxy(client, serial, user_id, entry))
        except BaseException:
            proxy_operations.record(database, kind, operation, "needs_review", intent)
            _free_phone_for_review(intent, holder)
            raise
        if not tried.get("applied"):
            with database.transaction():
                proxy_service.release_proxy(profile_id)
                proxy_operations.record(database, kind, operation, "abandoned", intent, {"applied": False})
                android_devices.release_job(serial, holder)
            raise AdbError("Traffic didn't get through this proxy, so the phone kept its old one.")
        proxy_operations.record(database, kind, operation, "external_done", intent, {"applied": True})
        _link_proxy(profile_id, entry, previous)
        with database.transaction():
            proxy_operations.record(database, kind, operation, "settled", intent, {"applied": True})
            android_devices.release_job(serial, holder)
    return tried


PROXY_REVIEW_NOTE = "A proxy change on the phone didn't finish. Check this account's proxy."


def _free_phone_for_review(intent: dict, holder: str) -> None:
    """A proxy change that stopped part-way leaves only its own Android user's proxy in doubt: each user's
    companion app keeps its own proxy. That account goes on hold, so no queued job or visit uses it, and
    the phone is freed so its other users keep working through their jobs. The hold is set first, so the
    queue never sees the phone free while this account could still be picked."""
    profile_dir = PROFILES_DIR / intent["profile_id"]
    try:
        config = account_store.read(profile_dir)
    except (OSError, ValueError):
        config = None
    if config is not None and not account_hold.on_hold(config):
        account_hold.hold(config, PROXY_REVIEW_NOTE, datetime.now(timezone.utc))
        account_store.write(profile_dir, config)
    android_devices.phone_reservations.release(intent["phone"], holder, include_interrupted=True)


def _release_review_hold(profile_id: str) -> None:
    """Ends the hold `_free_phone_for_review` set, once the proxy is known. A hold the person set stays."""
    profile_dir = PROFILES_DIR / profile_id
    try:
        config = account_store.read(profile_dir)
    except (OSError, ValueError):
        return
    if (account_hold.on_hold(config) or {}).get("note") == PROXY_REVIEW_NOTE:
        account_hold.release(config, datetime.now(timezone.utc))
        account_store.write(profile_dir, config)


def _settle_open_move(database, profile_id: str, serial: str) -> None:
    """Before another proxy change, asks the companion app which proxy the unfinished one left, and
    settles it. The phone is held only for that check."""
    open_move = proxy_operations.open_phone_move(database, profile_id)
    if not open_move:
        return
    holder = open_move[0]
    acquired, current = android_devices.hold_for_maintenance(serial, holder, holder.split(":", 1)[1])
    if not acquired and current.get("holder") != holder:  # a reservation left by an older version is its own
        raise AdbError(android_devices.busy_message(serial))
    try:
        review_proxy_move(serial, holder)
    except ValueError as exc:
        raise AdbError(f"{exc} Check the account's proxy on the phone before trying another.") from exc
    finally:
        android_devices.phone_reservations.release(serial, holder, include_interrupted=True)


def reconcile_proxy_moves():
    database = database_for("accounts", PROFILES_DIR)
    if database is None:
        return
    kind = "proxy_move"
    for operation, state, intent, outcome in proxy_operations.unfinished(database, kind):
        profile_id, serial = intent["profile_id"], intent["phone"]
        holder = f"{kind}:{operation}"
        if state == "external_running":
            proxy_operations.record(database, kind, operation, "needs_review", intent, outcome)
            _free_phone_for_review(intent, holder)
        elif state == "needs_review":
            # Older versions kept the whole phone until someone checked it; only this account waits now.
            # A move that already freed its phone is left alone, so a hold the person lifted stays lifted.
            if (android_devices.phone_reservations.holder(serial) or {}).get("holder") == holder:
                _free_phone_for_review(intent, holder)
        elif state == "intent":
            with database.transaction():
                proxy_service.release_proxy(profile_id)
                proxy_operations.record(database, kind, operation, "abandoned", intent)
                android_devices.phone_reservations.release(serial, holder, include_interrupted=True)
        elif state == "external_done":
            pool = proxy_service.pool_by_id()
            entry = pool.get(intent["proxy_id"])
            if entry is None or not account_store.exists(PROFILES_DIR / profile_id):
                continue
            config = account_store.read(PROFILES_DIR / profile_id)
            if (config.get("network") or {}).get("proxy_id") != intent["proxy_id"]:
                _link_proxy(profile_id, entry, pool.get(intent.get("old_proxy_id")), observe_screen=False)
            with database.transaction():
                proxy_operations.record(database, kind, operation, "settled", intent, outcome)
                android_devices.phone_reservations.release(serial, holder, include_interrupted=True)


def review_proxy_move(serial: str, holder: str):
    database = database_for("accounts", PROFILES_DIR)
    if not database or not holder.startswith("proxy_move:"):
        return
    kind, operation = holder.split(":", 1)
    entry = next((item for item in proxy_operations.unfinished(database, kind) if item[0] == operation), None)
    if not entry:
        return
    _, state, intent, _ = entry
    profile_id = intent["profile_id"]
    config, runtime, _ = android_network._account(profile_id)
    if (android_devices.canonical_serial(runtime["device_serial"]) != android_devices.canonical_serial(serial)
            or runtime["android_user_id"] != intent["user_id"]):
        raise ValueError("The account's Android user changed while the proxy move was interrupted.")
    with android_devices.phone_lock(serial, job=True):
        status = agent_call(_client(), serial, intent["user_id"], "status", STATUS_TIMEOUT_S)
        pool = proxy_service.pool_by_id()
        target = pool.get(intent["proxy_id"])
        previous = pool.get(intent.get("old_proxy_id"))
        if target and android_network.evaluate_status(status, target)[0] == "tunnel_on":
            proxy_operations.record(database, kind, operation, "external_done", intent, {"applied": True})
            if (config.get("network") or {}).get("proxy_id") != intent["proxy_id"]:
                _link_proxy(profile_id, target, previous, observe_screen=False)
            proxy_operations.record(database, kind, operation, "settled", intent, {"applied": True})
        elif state != "external_done" and previous and android_network.evaluate_status(status, previous)[0] == "tunnel_on":
            with database.transaction():
                proxy_service.release_proxy(profile_id)
                proxy_operations.record(database, kind, operation, "abandoned", intent, {"applied": False})
        else:
            raise ValueError("The companion app could not confirm which proxy the Android user kept.")
    _release_review_hold(profile_id)


def _direct_to_proxy(profile_id: str, proxy_id: str) -> dict:
    """A Direct account gets its first proxy. Its VPN isn't running, so the proxy can't be tried
    first: setup runs again instead, sending the proxy, turning the kill switch on and checking the
    network. From then on the account never reaches the internet without its proxy."""
    from backend.services import android_setup  # it imports this module
    entry = proxy_service.assign_proxy_by_id(profile_id, proxy_id, surface="phone")
    _link_proxy(profile_id, entry)
    try_sync_details(profile_id)
    android_setup.start(profile_id)
    return {"status": "not_set_up", "reason": "Setting up the proxy and kill switch on the phone…",
            "checked_at": None, "exit_ip": None, "exit_timezone": None}


# --- PIN -----------------------------------------------------------------------------------------

def set_pin(serial: str, pin: str | None) -> dict:
    """Sets (or with None clears) the PIN in every set-up Android user of the phone."""
    if pin is not None and not PIN_RE.fullmatch(pin):
        raise ValueError("The PIN is 4 digits.")
    client = _client()
    ensure_primary(serial, client)
    current = stored_pin(serial)
    with android_devices.phone_lock(serial):
        for user_id, _ in _set_up_users(client, serial):
            args = {"current_pin": current or ""}
            if pin is None:
                _with_user(client, serial, user_id, lambda uid=user_id: agent_call(
                    client, serial, uid, "clear_pin", STATUS_TIMEOUT_S, args))
            else:
                _with_user(client, serial, user_id, lambda uid=user_id: agent_call(
                    client, serial, uid, "set_pin", STATUS_TIMEOUT_S, {**args, "pin": pin}))
    _store_pin(serial, pin)
    return {"pin_set": pin is not None}


def apply_pin(client: AdbClient, serial: str, user_id: int) -> None:
    """Gives a newly set-up account the phone's PIN, which this primary PC keeps."""
    pin = stored_pin(serial)
    if pin:
        agent_call(client, serial, user_id, "set_pin", STATUS_TIMEOUT_S, {"pin": pin, "current_pin": pin})
