"""The central server (Gemini Key Router): this PC's link to it, and the proxies it leases to this PC.

Connecting enrolls this PC as a device of one server user with a one-time enrollment code (`en-…`).
The server answers with a device token (`dv-…`), saved in `central_server.json`, created readable
only by this user and never returned by the local API except to set up Gemini (`gemini_token`).

Leased proxies belong to a proxy source whose provider is `central`. Each lease becomes one pool
entry: a SOCKS5 login on the server's relay (username = lease id, password = lease secret). The
real proxy behind it stays on the server, which gives it to this user only. Many entries share the
relay's host and port and differ by username, so entries are matched on host, port and username.

- `lease_proxies` asks for new leases (one per entry; accounts share entries by Accounts per proxy).
- `sync_source` brings the pool in line with the server: entries whose lease ended are marked
  `lease_ended` (Poor proxy, no new account joins), and active leases missing here are added back.
- Deleting an entry returns its lease to the server (`release_leases`).
"""
from __future__ import annotations

import json
import os
import platform
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx

from backend.config import DATA_DIR

REQUEST_TIMEOUT = 20
MAX_LEASES_PER_REQUEST = 50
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
           "device": state.get("device"), "error": None}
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

def _entry(lease: dict, source_id: str) -> dict:
    proxy = lease.get("proxy") or {}
    if not proxy.get("host") or not proxy.get("port"):
        raise CentralError("The central server has no relay set up yet (RELAY_HOST), so it can't hand out proxies.", 503)
    return {"id": f"proxy_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}", "host": str(proxy["host"]),
            "port": int(proxy["port"]), "username": str(proxy.get("username") or lease["id"]),
            "password": str(proxy.get("password") or ""), "type": "socks5", "source_id": source_id,
            "lease_id": lease["id"], "country_code": lease.get("country_code"),
            "assigned": False, "profile_id": None, "profile_ids": [], "latency_ms": None, "last_checked": None,
            "timezone": None, "country": None, "region": None, "city": None, "geo_source": "unknown"}


def _central_source(source_id: str) -> dict:
    from backend.services import proxy_sources
    if not proxy_sources.exists(source_id):
        raise CentralError("This proxy source no longer exists.", 404)
    source = proxy_sources.get(source_id)
    if source["provider"] != "central":
        raise CentralError(f"{source['name']} isn't a central server source.")
    return source


def lease_proxies(source_id: str, count: int, country: str | None = None) -> dict:
    """Asks the server for `count` new proxies and adds them to the source. Stops early, keeping what
    it got, when the server has no more free proxies."""
    from backend.services import proxy_service
    _central_source(source_id)
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_LEASES_PER_REQUEST:
        raise CentralError(f"Ask for 1 to {MAX_LEASES_PER_REQUEST} proxies at a time.")
    country = (country or "").strip().upper() or None
    if country and (len(country) != 2 or not country.isalpha()):
        raise CentralError("Use a two-letter country code, such as US or DE.")
    added, stopped = [], None
    for _ in range(count):
        body = {"profile_id": f"slot-{uuid.uuid4().hex[:12]}", **({"country": country} if country else {})}
        try:
            lease = _request("POST", "/api/proxies/leases", json_body=body)
        except CentralError as exc:
            if not added:
                raise
            stopped = str(exc)  # e.g. 503: the server has no more free proxies; keep what came
            break
        added.append(_entry(lease, source_id))
    with proxy_service._proxy_assignment_lock:
        pool = proxy_service.load_proxy_pool()
        pool.extend(added)
        proxy_service.save_proxy_pool(pool)
    return {"added": len(added), "added_ids": [e["id"] for e in added], "requested": count, "stopped": stopped}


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
            elif not proxy.get("lease_ended"):
                proxy["lease_ended"] = True
                ended += 1
        missing = [_entry(lease, source_id) for lease_id, lease in active.items() if lease_id not in known]
        pool.extend(missing)
        proxy_service.save_proxy_pool(pool)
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
