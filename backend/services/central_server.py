"""The central server (Gemini Key Router): this PC's link to it, and the proxies it leases to this PC.

Connecting enrolls this PC as a device of one server user with a one-time enrollment code (`en-…`).
The server answers with a device token (`dv-…`), saved in `central_server.json`, created readable
only by this user and never returned by the local API except to set up Gemini (`gemini_token`).

Leased proxies belong to a proxy source whose provider is `central`. Each lease becomes one pool
entry: a SOCKS5 login on the server's relay. The server names its proxies by city, such as NY-2, and
the login's username is that name (older leases use the lease id). The real proxy behind a name stays
on the server, which may put a new one behind it while this PC is idle (when it dies); the name and
login stay the same, so nothing changes here. Many entries share the relay's host and port and differ
by username, so entries are matched on host, port and username.

- `cities` and `names` show what the server has free, by city code (NY) and by name (NY-2).
- `lease_proxies` asks for new leases (one per entry; accounts share entries by Accounts per proxy):
  any free names in a city (auto mode), the names picked, or, for servers without names, any proxy.
  It never falls back to another city.
- `sync_source` brings the pool in line with the server: entries whose lease ended are marked
  `lease_ended` (Poor proxy, no new account joins), names the server reports down are marked
  `central_down` (no new account joins until it is back), and active leases missing here are added back.
- Deleting an entry returns its lease to the server (`release_leases`).

`report_inventory` tells the server about what uses its proxies: the accounts on a leased proxy with
their health stage, the phones they run on (by a hash of the serial, never the serial) and whether each
is connected, and which accounts use each lease. Accounts on other proxies are not reported. It runs
after connecting, leasing and syncing, a few seconds after any change to the proxy pool (an account
deleted, cleaned or moved: `report_soon`), and every few minutes while connected (`report_tick`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from backend.config import DATA_DIR, PROFILES_DIR
from backend.stores import accounts as account_store

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 20
MAX_LEASES_PER_REQUEST = 50
CITY_CODE = re.compile(r"^[A-Z]{2,5}$")
PROXY_NAME = re.compile(r"^[A-Z]{2,5}-[1-9]\d{0,5}$")
STATE_FILE = DATA_DIR / "central_server.json"
_lock = threading.RLock()


class CentralError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# --- Saved link -----------------------------------------------------------------------------------

def _read() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(STATE_FILE)


def _pc_id(state: dict) -> str:
    """A random id for this PC, kept after disconnecting so enrolling again reuses the same device."""
    pc_id = state.get("pc_id")
    if isinstance(pc_id, str) and pc_id:
        return pc_id
    return f"pc-{uuid.uuid4().hex}"


def checked_url(value: str) -> str:
    """The server address without a trailing slash: HTTPS, or plain HTTP to this computer only."""
    url = (value or "").strip().rstrip("/")
    parsed = urlparse(url)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1") or (parsed.hostname or "").endswith(".localhost")
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or \
            not (parsed.scheme == "https" or (parsed.scheme == "http" and local)):
        raise CentralError("Enter the server address as https://your-server.example (plain http only for this computer).")
    return url


def _link() -> tuple[str, str]:
    state = _read()
    url, token = state.get("url"), state.get("token")
    if not (isinstance(url, str) and url and isinstance(token, str) and token):
        raise CentralError("Connect this PC to the central server first (Settings → Central server).", 409)
    return url, token


def _request(method: str, path: str, *, url: str | None = None, token: str | None = None, json_body: dict | None = None) -> dict | list:
    if url is None:
        url, token = _link()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = httpx.request(method, f"{url}{path}", headers=headers, json=json_body, timeout=REQUEST_TIMEOUT)
    except httpx.HTTPError as exc:
        raise CentralError(f"Couldn't reach the central server: {exc.__class__.__name__}", 502) from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code == 401:
        raise CentralError("The central server no longer accepts this PC. Connect it again with a new enrollment code.", 401)
    if response.status_code >= 400:
        message = data.get("error") if isinstance(data, dict) else None
        raise CentralError(str(message or f"The central server answered {response.status_code}."), response.status_code)
    return data


def status() -> dict:
    """The saved link and, when connected, who this PC is on the server. Never the token."""
    state = _read()
    out = {"connected": bool(state.get("token")), "url": state.get("url") or "", "user": state.get("user"),
           "device": state.get("device"), "error": None, "last_report": last_report()}
    if not out["connected"]:
        return out
    try:
        me = _request("GET", "/api/me")
        if isinstance(me, dict):
            out["user"] = me.get("user") or out["user"]
            out["device"] = me.get("device") or out["device"]
    except CentralError as exc:
        out["error"] = str(exc)
    return out


def connect(url: str, code: str, name: str | None = None) -> dict:
    url = checked_url(url)
    code = (code or "").strip()
    if not code.startswith("en-") or len(code) > 200:
        raise CentralError("Paste the enrollment code from the server's Users & devices page (it starts with en-).")
    with _lock:
        state = _read()
        pc_id = _pc_id(state)
        name = (name or "").strip()[:100] or platform.node()[:100] or "PC"
        out = _request("POST", "/api/devices/enroll", url=url, json_body={"code": code, "pc_id": pc_id, "name": name})
        if not isinstance(out, dict) or not out.get("token"):
            raise CentralError("The central server gave no device token.", 502)
        _write({"url": url, "token": out["token"], "pc_id": pc_id, "user": out.get("user"),
                "device": {"id": out.get("device_id"), "name": name}, "connected_at": int(time.time())})
    try_report_inventory()
    return status()


def disconnect() -> None:
    """Forgets the token on this PC. Leased proxies stay in the pool until their source is synced or they are deleted."""
    with _lock:
        state = _read()
        if state:
            _write({"pc_id": _pc_id(state)})


def gemini_token() -> dict:
    """The server address and device token, for sending this app's Gemini calls through the server."""
    url, token = _link()
    return {"base_url": url, "token": token}


# --- Leases ---------------------------------------------------------------------------------------

def _location(lease: dict) -> dict:
    """Where the proxy exits, as the server last saw it. The relay address is on this LAN, so looking it up
    here would need a check through the relay; the server's answer is used instead (Check status refreshes it)."""
    loc = lease.get("location")
    if not isinstance(loc, dict) or not (loc.get("timezone") or loc.get("exit_ip")):
        return {}
    checked = loc.get("checked_at")
    return {"exit_ip": loc.get("exit_ip"), "country_code": loc.get("country_code") or lease.get("country_code"),
            "city": loc.get("city"), "timezone": loc.get("timezone"), "geo_source": "proxy_exit_lookup",
            "geo_checked_at": datetime.fromtimestamp(checked / 1000, timezone.utc).isoformat()
            if isinstance(checked, (int, float)) else None, "geo_last_error": None}


def _name_fields(lease: dict) -> dict:
    """The server's name for this proxy (NY-2), its city code, and whether it is down right now."""
    return {"central_name": lease.get("name") or None, "central_city": lease.get("city") or None,
            "central_down": bool(lease.get("down"))}


def _entry(lease: dict, source_id: str) -> dict:
    proxy = lease.get("proxy") or {}
    if not proxy.get("host") or not proxy.get("port"):
        raise CentralError("The central server has no relay set up yet (RELAY_HOST), so it can't hand out proxies.", 503)
    return {"id": f"proxy_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}", "host": str(proxy["host"]),
            "port": int(proxy["port"]), "username": str(proxy.get("username") or lease["id"]),
            "password": str(proxy.get("password") or ""), "type": "socks5", "source_id": source_id,
            "lease_id": lease["id"], "country_code": lease.get("country_code"),
            "assigned": False, "profile_id": None, "profile_ids": [], "latency_ms": None, "last_checked": None,
            "timezone": None, "country": None, "region": None, "city": None, "geo_source": "unknown",
            **_location(lease), **_name_fields(lease)}


def _central_source(source_id: str) -> dict:
    from backend.services import proxy_sources
    if not proxy_sources.exists(source_id):
        raise CentralError("This proxy source no longer exists.", 404)
    source = proxy_sources.get(source_id)
    if source["provider"] != "central":
        raise CentralError(f"{source['name']} isn't a central server source.")
    return source


def cities() -> dict:
    """Cities where the server has named proxies, with how many this user could take now:
    {named, cities: [{city, free}]}. `named` is false for an older server that has no names at all."""
    try:
        out = _request("GET", "/api/proxies/cities")
    except CentralError as exc:
        if exc.status == 404:
            return {"named": False, "cities": []}
        raise
    listed = [c for c in out if isinstance(c, dict) and isinstance(c.get("city"), str)] if isinstance(out, list) else []
    return {"named": True, "cities": listed}


def names(city: str | None = None) -> list[dict]:
    """Names this user could take now, and the ones they hold: [{name, city, yours, down}]. Never an IP."""
    city = _city_code(city) if city else None
    out = _request("GET", "/api/proxies/names" + (f"?city={city}" if city else ""))
    return [n for n in out if isinstance(n, dict) and isinstance(n.get("name"), str)] if isinstance(out, list) else []


def _city_code(value: str | None) -> str:
    code = (value or "").strip().upper()
    if not CITY_CODE.match(code):
        raise CentralError("Choose a city, such as NY.")
    return code


def lease_proxies(source_id: str, count: int | None = None, country: str | None = None,
                  city: str | None = None, picked: list[str] | None = None) -> dict:
    """Asks the server for new proxies and adds them to the source: `count` free names in `city` (auto mode),
    the names in `picked`, or (servers without names) `count` proxies of any city or of `country`.
    Stops early, keeping what it got, when the server has no more; never takes another city instead."""
    from backend.services import proxy_service
    _central_source(source_id)
    requests: list[dict]
    already: list[str] = []
    if picked:
        wanted = list(dict.fromkeys((n or "").strip().upper() for n in picked))
        if len(wanted) > MAX_LEASES_PER_REQUEST or not all(PROXY_NAME.match(n) for n in wanted):
            raise CentralError(f"Pick 1 to {MAX_LEASES_PER_REQUEST} names, such as NY-2.")
        # A name already in this source needs no second entry: its accounts share it by Accounts per proxy.
        here = {p.get("central_name") for p in proxy_service.load_proxy_pool()
                if p.get("source_id") == source_id and not p.get("lease_ended")}
        already = [n for n in wanted if n in here]
        requests = [{"name": n} for n in wanted if n not in here]
        if not requests:
            return {"added": 0, "added_ids": [], "requested": len(wanted), "stopped": None, "already": already}
    else:
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_LEASES_PER_REQUEST:
            raise CentralError(f"Ask for 1 to {MAX_LEASES_PER_REQUEST} proxies at a time.")
        if city:
            requests = [{"city": _city_code(city)}] * count
        else:
            country = (country or "").strip().upper() or None
            if country and (len(country) != 2 or not country.isalpha()):
                raise CentralError("Use a two-letter country code, such as US or DE.")
            requests = [{"country": country} if country else {}] * count
    added, stopped = [], None
    for ask in requests:
        body = {"profile_id": f"slot-{uuid.uuid4().hex[:12]}", **ask}
        try:
            lease = _request("POST", "/api/proxies/leases", json_body=body)
        except CentralError as exc:
            if not added:
                raise
            stopped = str(exc)  # e.g. 503: the server has no more free proxies; keep what came
            break
        try:
            added.append(_entry(lease, source_id))
        except CentralError:
            # No relay login came with it (the server has no RELAY_HOST): give the lease straight back,
            # so the server doesn't keep a proxy for this user that this PC can't use.
            release_leases([lease["id"]])
            if not added:
                raise
            stopped = "The central server has no relay set up yet (RELAY_HOST)."
            break
    with proxy_service._proxy_assignment_lock:
        pool = proxy_service.load_proxy_pool()
        pool.extend(added)
        proxy_service.save_proxy_pool(pool)
    try_report_inventory()
    return {"added": len(added), "added_ids": [e["id"] for e in added], "requested": len(requests) + len(already),
            "stopped": stopped, "already": already}


def sync_source(source_id: str) -> dict:
    """Marks entries whose lease ended on the server, and adds back active leases this PC is missing."""
    from backend.services import proxy_service
    _central_source(source_id)
    leases = _request("GET", "/api/proxies/leases")
    # The server lists every device of this user; only this PC's leases belong in this pool.
    device_id = ((_read().get("device") or {}).get("id"))
    active = {l["id"]: l for l in leases if isinstance(l, dict) and l.get("state") == "active"
              and (device_id is None or l.get("device_id") == device_id)} if isinstance(leases, list) else {}
    with proxy_service._proxy_assignment_lock:
        pool = proxy_service.load_proxy_pool()
        known = {p.get("lease_id") for p in pool if p.get("lease_id")}
        ended = restored = 0
        for proxy in pool:
            if proxy.get("source_id") != source_id or not proxy.get("lease_id"):
                continue
            if proxy["lease_id"] in active:
                if proxy.pop("lease_ended", None):
                    restored += 1
                proxy.update(_name_fields(active[proxy["lease_id"]]))
                if proxy.get("geo_source") in (None, "", "unknown"):
                    proxy.update(_location(active[proxy["lease_id"]]))
            elif not proxy.get("lease_ended"):
                proxy["lease_ended"] = True
                ended += 1
        missing = [_entry(lease, source_id) for lease_id, lease in active.items() if lease_id not in known]
        pool.extend(missing)
        proxy_service.save_proxy_pool(pool)
    try_report_inventory()
    return {"active": len(active), "added": len(missing), "added_ids": [e["id"] for e in missing],
            "ended": ended, "restored": restored}


def release_leases(lease_ids: list[str]) -> dict:
    """Returns leases to the server. A lease the server already ended counts as returned."""
    returned, failed = 0, []
    if not lease_ids:
        return {"returned": 0, "failed": []}
    try:
        _link()
    except CentralError:
        return {"returned": 0, "failed": list(lease_ids)}
    for lease_id in lease_ids:
        try:
            _request("DELETE", f"/api/proxies/leases/{lease_id}")
            returned += 1
        except CentralError as exc:
            if exc.status in (404, 409):  # unknown here, or already ended on the server
                returned += 1
            else:
                failed.append(lease_id)
    return {"returned": returned, "failed": failed}


# --- What this PC runs ----------------------------------------------------------------------------

def _phone_id(pc_id: str, serial: str) -> str:
    """A stable id for a phone that doesn't reveal its serial: salted with this PC's id."""
    return "ph_" + hashlib.sha256(f"{pc_id}:{serial}".encode()).hexdigest()[:20]


def _epoch_ms(value) -> int | None:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def _profile_ids() -> list[str]:
    if not PROFILES_DIR.exists():
        return []
    return [entry.name for entry in PROFILES_DIR.iterdir() if entry.is_dir() and account_store.exists(entry)]


def _connected_phones() -> dict[str, str]:
    """ADB state of each plugged-in phone right now (`device` means usable), by serial. Empty without ADB."""
    from backend.services import android_devices
    try:
        return {d["serial"]: d.get("state") or "unknown" for d in android_devices._client().devices()}
    except Exception:  # noqa: BLE001 - no adb, or adb hung: report phones as not connected
        return {}


def _phone_status(serial: str, connected: dict[str, str]) -> str:
    state = connected.get(serial)
    if state == "device":
        return "online"
    return {"unauthorized": "unauthorized", "offline": "offline"}.get(state or "", "disconnected")


def _account_health() -> dict[str, dict]:
    """Each account's health stage, read from saved history only (no queue sync, so it is safe to run on a timer)."""
    from backend.services import account_health
    history = account_health._load_history()
    out = {}
    for profile_id, config in account_health._profile_configs().items():
        try:
            health = account_health.compute(config, account_health.entries_for(history, profile_id))
        except Exception:  # noqa: BLE001 - one broken account must not drop the report
            health = {"stage": None, "reason": None}
        out[profile_id] = {"name": config.get("name") or profile_id, "stage": health.get("stage"), "reason": health.get("reason")}
    return out


def inventory(pc_id: str) -> dict:
    """The report for the server, limited to what uses its proxies: accounts on a leased proxy, the phones
    they run on, and who uses each lease. Accounts on other proxies, and phones without such accounts,
    stay on this PC."""
    from backend.services import android_devices, proxy_service
    leases, lease_of = {}, {}
    pool = proxy_service.load_proxy_pool()
    for proxy in pool:
        if proxy.get("lease_id"):
            for pid in proxy_service.holders(proxy):
                lease_of[pid] = proxy["lease_id"]
    central = [pid for pid in _profile_ids() if pid in lease_of]
    links = android_devices.linked_profiles()
    phone_of = {link["profile_id"]: link["runtime"].get("device_serial") for link in links if link["profile_id"] in lease_of}
    per_phone: dict[str, int] = {}
    for pid in central:
        serial = phone_of.get(pid)
        if serial:
            per_phone[serial] = per_phone.get(serial, 0) + 1
    records = android_devices.load_store()["devices"]
    connected = _connected_phones() if per_phone else {}
    phones = []
    for serial in per_phone:
        record = records.get(serial) or {}
        model = " ".join(p for p in (record.get("manufacturer"), record.get("model")) if p) or None
        phones.append({"id": _phone_id(pc_id, serial), "label": (record.get("label") or model or "Phone")[:100],
                       "model": model, "android": str(record["android_version"]) if record.get("android_version") else None,
                       "accounts": per_phone[serial], "last_seen": _epoch_ms(record.get("last_seen")),
                       "status": _phone_status(serial, connected), "busy": bool(android_devices.job_on(serial))})
    for proxy in pool:
        if not proxy.get("lease_id"):
            continue
        use = {"browser": 0, "phones": {}}
        for pid in proxy_service.holders(proxy):
            serial = phone_of.get(pid)
            if serial:
                key = _phone_id(pc_id, serial)
                use["phones"][key] = use["phones"].get(key, 0) + 1
            else:
                use["browser"] += 1
        leases[proxy["lease_id"]] = use
    health = _account_health() if central else {}
    accounts = []
    for pid in central:
        h = health.get(pid) or {}
        serial = phone_of.get(pid)
        accounts.append({"id": "ac_" + hashlib.sha256(f"{pc_id}:{pid}".encode()).hexdigest()[:20],
                         "name": str(h.get("name") or pid)[:100], "phone": _phone_id(pc_id, serial) if serial else None,
                         "stage": h.get("stage"), "reason": (h.get("reason") or None) and str(h["reason"])[:200],
                         "lease": lease_of[pid]})
    on_phones = sum(per_phone.values())
    return {"phones": phones, "accounts": {"browser": len(central) - on_phones, "phone": on_phones},
            "account_list": accounts, "leases": leases}


# The last report this app sent (since it started), for Settings → Central server.
_last_report: dict | None = None


def last_report() -> dict | None:
    return dict(_last_report) if _last_report else None


def report_inventory() -> dict:
    """Sends the report now and returns what it held. Raises CentralError when it can't be sent."""
    global _last_report
    url, token = _link()
    body = inventory(_pc_id(_read()))
    summary = {"accounts": len(body["account_list"]), "phones": len(body["phones"]), "leases": len(body["leases"])}
    try:
        _request("PUT", "/api/me/inventory", url=url, token=token, json_body=body)
    except CentralError as exc:
        _last_report = {"at": int(time.time() * 1000), "ok": False, "error": str(exc), **summary}
        raise
    _last_report = {"at": int(time.time() * 1000), "ok": True, "error": None, **summary}
    return last_report()


def try_report_inventory() -> bool:
    """Best effort: the report only feeds the server's admin pages, so a failure never stops the caller."""
    try:
        report_inventory()
        return True
    except CentralError as exc:
        if exc.status != 409:  # 409: not connected
            logger.info("central_inventory_report_failed", extra={"event": "central_inventory_report_failed", "error": str(exc)})
    except Exception:  # noqa: BLE001 - a broken report must not break leasing or the scheduler
        logger.exception("central_inventory_report_failed")
    return False


REPORT_SOON_SECONDS = 3
_soon_lock = threading.Lock()
_soon_timer: threading.Timer | None = None


def report_soon(delay: float | None = None) -> None:
    """After the proxy pool changed: report once things settle, so the server stops showing accounts that
    were deleted, cleaned or moved. Several changes in a row send one report."""
    global _soon_timer
    if not _read().get("token"):
        return
    with _soon_lock:
        if _soon_timer:
            _soon_timer.cancel()
        _soon_timer = threading.Timer(REPORT_SOON_SECONDS if delay is None else delay, try_report_inventory)
        _soon_timer.daemon = True
        _soon_timer.start()


_real_report_soon = report_soon  # tests switch report_soon off; this keeps the real one reachable


def report_tick() -> None:
    """Scheduled every few minutes: keeps the server's view of this PC current while connected."""
    if _read().get("token"):
        try_report_inventory()
