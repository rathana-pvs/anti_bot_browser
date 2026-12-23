"""Replace bad pool proxies through the Webshare API.

Each Webshare proxy source keeps its own API key (see proxy_sources), saved only on this PC and
never sent anywhere but proxy.webshare.io. A proxy is replaced with its own source's key, and the
new proxy joins that same source.

A replacement asks Webshare to swap one proxy's IP for another in the same country, then adds
the new proxy to the pool as Available and looks up its location.

Accounts are never moved automatically: a new IP is a risk the person times themselves. The old
entry stays with its accounts, marked `replaced_by`, so each account shows "Proxy replaced" until
someone gives it another proxy; it takes no new account. With no account on it, it is deleted.

One proxy per Webshare replacement, so the old→new pair is never ambiguous.
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone

import httpx

from backend.services import proxy_service, proxy_sources
from backend.db.runtime import database_for
from backend.stores import accounts as account_store
from backend.stores import proxy_operations

API_BASE = "https://proxy.webshare.io/api"
REQUEST_TIMEOUT = 20
POLL_SECONDS = 3
REPLACE_TIMEOUT = 300


class WebshareError(RuntimeError):
    pass


def key_for(proxy: dict) -> str:
    """The API key of the proxy's own source, or why it can't be replaced."""
    source = proxy_sources.source_of(proxy)
    if source["provider"] != "webshare":
        raise WebshareError(f"{source['name']} isn't a Webshare source, so its proxies can't be replaced here.")
    key = proxy_sources.api_key(source["id"])
    if not key:
        raise WebshareError(f"Add the Webshare API key to {source['name']} first (its settings on the Proxies page).")
    return key


# --- HTTP ---------------------------------------------------------------------------------------

def _request(method: str, path: str, key: str | None = None, **kwargs) -> dict:
    if not key:
        raise WebshareError("Add the source's Webshare API key on the Proxies page first.")
    # A full URL is only ever a `next` page link Webshare gave, and the key goes nowhere else.
    if path.startswith(("http://", "https://")):
        if not path.startswith(f"{API_BASE}/"):
            raise WebshareError("Webshare sent a page link outside its API.")
        url = path
    else:
        url = f"{API_BASE}{path}"
    try:
        response = httpx.request(method, url, headers={"Authorization": f"Token {key}"},
                                 timeout=REQUEST_TIMEOUT, **kwargs)
    except httpx.HTTPError as exc:
        raise WebshareError(f"Couldn't reach Webshare: {exc.__class__.__name__}") from exc
    if response.status_code in (401, 403):
        raise WebshareError("Webshare rejected the API key.")
    if response.status_code >= 400:
        try:
            detail = response.json()
        except ValueError:
            detail = response.text[:200]
        raise WebshareError(f"Webshare answered {response.status_code}: {detail}")
    return response.json()


def verify_key(key: str) -> None:
    _request("GET", "/v2/proxy/list/", key, params={"mode": "direct", "page": 1, "page_size": 1})


def find_webshare_proxy(ip: str, key: str) -> dict | None:
    data = _request("GET", "/v2/proxy/list/", key, params={"mode": "direct", "proxy_address": ip, "page_size": 10})
    return next((p for p in data.get("results") or [] if p.get("proxy_address") == ip), None)


def _replace(ip: str, country_code: str | None, key: str) -> dict:
    replace_with = ([{"type": "country", "country_code": country_code, "count": 1}] if country_code
                    else [{"type": "any", "count": 1}])
    return _request("POST", "/v3/proxy/replace/", key, json={
        "to_replace": {"type": "ip_address", "ip_addresses": [ip], "count": 1},
        "replace_with": replace_with, "dry_run": False})


def _wait_for(replacement_id: int, key: str, sleep=time.sleep, timeout: float = REPLACE_TIMEOUT) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        state = _request("GET", f"/v3/proxy/replace/{replacement_id}/", key)
        if state.get("state") == "completed":
            return state
        if state.get("state") == "failed":
            raise WebshareError(state.get("error") or state.get("error_code") or "Webshare couldn't replace this proxy.")
        if time.monotonic() > deadline:
            raise WebshareError("Webshare is still replacing this proxy. Check again in a few minutes.")
        sleep(POLL_SECONDS)


REPLACED_PAGES = 20
MAX_HOPS = 5


def _replaced_rows(key: str, **params) -> list[dict]:
    """Rows of Webshare's replaced-proxy list, following its pages."""
    rows, page = [], 1
    while page <= REPLACED_PAGES:
        data = _request("GET", "/v2/proxy/list/replaced/", key, params={**params, "page": page, "page_size": 100})
        rows += data.get("results") or []
        if not data.get("next"):
            break
        page += 1
    return rows


def _latest(rows: list[dict], ip: str, port: int | None = None) -> tuple[str, int] | None:
    matches = [r for r in rows if r.get("proxy") == ip and r.get("replaced_with")
               and (port is None or r.get("proxy_port") in (None, port))]
    if not matches:
        return None
    row = max(matches, key=lambda r: r.get("created_at") or "")
    return row["replaced_with"], int(row["replaced_with_port"])


def _replaced_with(replacement_id: int, ip: str, key: str) -> tuple[str, int]:
    found = _latest(_replaced_rows(key, proxy_list_replacement=replacement_id), ip) or _latest(_replaced_rows(key), ip)
    if not found:
        raise WebshareError("Webshare finished, but didn't say which proxy replaced this one.")
    return found


def already_replaced(ip: str, port: int | None, key: str) -> tuple[str, int, dict] | None:
    """The proxy that now stands in for an IP Webshare already swapped (by an earlier run that
    stopped before adding it, the dashboard or auto-replace), following a chain of swaps to the
    one still in the account. None when Webshare never replaced it."""
    rows = _replaced_rows(key)
    current, current_port = ip, port
    for _ in range(MAX_HOPS):
        nxt = _latest(rows, current, current_port)
        if not nxt:
            return None
        current, current_port = nxt
        found = find_webshare_proxy(current, key)
        if found:
            return current, current_port, found
    return None


# --- Sync ---------------------------------------------------------------------------------------

LIST_PAGES = 100
LIST_PAGE_SIZE = 100


def list_proxies(key: str) -> list[dict]:
    """Every proxy in the Webshare account, following its pages."""
    rows, page = [], 1
    while page <= LIST_PAGES:
        data = _request("GET", "/v2/proxy/list/", key, params={"mode": "direct", "page": page, "page_size": LIST_PAGE_SIZE})
        rows += data.get("results") or []
        if not data.get("next"):
            break
        page += 1
    return rows


def _webshare_source(source_id: str) -> tuple[dict, str]:
    if not proxy_sources.exists(source_id):
        raise WebshareError("This proxy source no longer exists.")
    source = proxy_sources.get(source_id)
    if source["provider"] != "webshare":
        raise WebshareError(f"{source['name']} isn't a Webshare source.")
    key = proxy_sources.api_key(source_id)
    if not key:
        raise WebshareError(f"Add the Webshare API key to {source['name']} first (its settings on the Proxies page).")
    return source, key


def _listed_rows(key: str) -> list[dict]:
    return [r for r in list_proxies(key) if r.get("proxy_address") and r.get("port") and r.get("valid") is not False]


def _surface(profile_id: str) -> str | None:
    """'phone' or 'pc' for the account using a proxy; None when it is gone."""
    from backend.config import PROFILES_DIR
    from backend.services.android_devices import ANDROID_RUNTIME
    try:
        config = account_store.read(PROFILES_DIR / profile_id)
    except (OSError, ValueError):
        return None
    return "phone" if (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME else "pc"


def _elsewhere(source: dict, rows: list[dict], pool: list[dict]) -> tuple[list[dict], list[dict]]:
    """Proxies the source's Webshare account lists that sit in another source: (movable, kept with a reason).

    Moving changes only the proxy's source. A proxy stays where it is when another API source lists it
    too (two sources on one Webshare account would pass it back and forth), when its protocol differs
    from this source's, or when an account using it is on a surface this source doesn't serve."""
    listed = {(r["proxy_address"], int(r["port"])) for r in rows}
    names = {s["id"]: s["name"] for s in proxy_sources.list_public()}
    movable, kept = [], []
    for proxy in pool:
        current = proxy.get("source_id") or proxy_sources.DEFAULT_ID
        if current == source["id"] or proxy.get("replaced_by") or (proxy.get("host"), proxy.get("port")) not in listed:
            continue
        item = {"id": proxy["id"], "host": proxy.get("host"), "port": proxy.get("port"),
                "from_source_id": current, "from_source": names.get(current, current),
                "accounts": len(proxy_service.holders(proxy))}
        surfaces = {_surface(pid) for pid in proxy_service.holders(proxy)} - {None}
        if proxy_sources.uses_api(proxy_sources.get(current)):
            kept.append({**item, "reason": f"{item['from_source']} gets it from its own API too"})
        elif (proxy.get("type") or "socks5") != source["protocol"]:
            kept.append({**item, "reason": f"it is {(proxy.get('type') or 'socks5').upper()} and "
                                           f"{source['name']} is {source['protocol'].upper()}"})
        elif any(surface != source["use_on"] for surface in surfaces) and source["use_on"] != "both":
            where = "a phone" if "phone" in surfaces else "a PC"
            kept.append({**item, "reason": f"{where} account uses it and {source['name']} is for "
                                           f"{'PC' if source['use_on'] == 'pc' else 'phone'} accounts only"})
        else:
            movable.append(item)
    return movable, kept


def sync_source(source_id: str) -> dict:
    """Adds the Webshare account's proxies that aren't in the pool yet to the source.

    Proxies already in another source are reported, never moved here: `in_other_sources` can be moved
    with `move_into_source` once the person confirms, `kept_elsewhere` stay with the reason. Pool proxies
    of this source that Webshare no longer lists are counted, not deleted: they may still hold accounts,
    and the person decides what to do with them."""
    source, key = _webshare_source(source_id)
    rows = _listed_rows(key)
    lines = [f"{r['proxy_address']}:{int(r['port'])}:{r.get('username') or ''}:{r.get('password') or ''}" for r in rows]
    result = proxy_service.import_proxies_from_text("\n".join(lines), source_id) if lines else {
        "added": 0, "skipped": 0, "total": len(proxy_service.load_proxy_pool()), "added_ids": []}
    pool = proxy_service.load_proxy_pool()
    listed = {(r["proxy_address"], int(r["port"])) for r in rows}
    gone = [p for p in pool
            if (p.get("source_id") or proxy_sources.DEFAULT_ID) == source_id and not p.get("replaced_by")
            and (p.get("host"), p.get("port")) not in listed]
    movable, kept = _elsewhere(source, rows, pool)
    return {**result, "listed": len(rows), "not_in_webshare": len(gone),
            "in_other_sources": movable, "kept_elsewhere": kept}


def move_into_source(source_id: str, proxy_ids: list[str]) -> dict:
    """Moves the chosen proxies, which this source's Webshare account lists, into the source.

    Only each proxy's `source_id` changes: its address, login, protocol, accounts and the accounts'
    own proxies stay exactly as they are, and nothing is replaced. The rules are checked again against
    the Webshare list now, so a proxy that may no longer move stays where it is and is reported."""
    source, key = _webshare_source(source_id)
    rows = _listed_rows(key)
    wanted = set(proxy_ids)
    with proxy_service._proxy_assignment_lock:
        pool = proxy_service.load_proxy_pool()
        movable, kept = _elsewhere(source, rows, pool)
        moving = {item["id"] for item in movable} & wanted
        for proxy in pool:
            if proxy["id"] in moving:
                proxy["source_id"] = source_id
        if moving:
            proxy_service.save_proxy_pool(pool, raise_errors=True)
    return {"moved": len(moving), "kept": [item for item in kept if item["id"] in wanted],
            "not_movable": len(wanted - moving - {item["id"] for item in kept})}


# --- Replacement --------------------------------------------------------------------------------

def replace_one(proxy_id: str, sleep=time.sleep) -> dict:
    """Replaces one pool proxy at Webshare. Its accounts stay on it, marked replaced."""
    old = next((p for p in proxy_service.load_proxy_pool(raise_errors=True) if p.get("id") == proxy_id), None)
    if not old:
        raise WebshareError("This proxy is no longer in the pool.")
    if old.get("replaced_by"):
        raise WebshareError(f"Already replaced by {old.get('replaced_by_address') or 'another proxy'}.")
    key = key_for(old)
    ip = old["host"]
    if database := database_for("accounts", proxy_service.PROXY_POOL_FILE):
        return _replace_durably(database, old, key, sleep)
    found = find_webshare_proxy(ip, key)
    if not found:
        # Webshare may have swapped it already; then only the pool is behind, and is caught up.
        earlier = already_replaced(ip, old.get("port"), key)
        if not earlier:
            raise WebshareError(f"{ip} isn't one of your Webshare proxies.")
        new_ip, new_port, fresh = earlier
        return {**_adopt(old, new_ip, new_port, fresh, {}), "already_replaced": True,
                "country_code": fresh.get("country_code")}
    replacement = _replace(ip, found.get("country_code"), key)
    _wait_for(int(replacement["id"]), key, sleep=sleep)
    new_ip, new_port = _replaced_with(int(replacement["id"]), ip, key)
    return {**_adopt(old, new_ip, new_port, find_webshare_proxy(new_ip, key) or {}, found),
            "country_code": found.get("country_code")}


def _replace_durably(database, old, key, sleep):
    proxy_id, ip = old["id"], old["host"]
    kind = "webshare_replace"
    intent = {"proxy_id": proxy_id, "host": ip, "port": old.get("port"), "source_id": old.get("source_id")}
    state, receipt = proxy_operations.load(database, kind, proxy_id)
    if state == "settled":
        return receipt["result"]
    if state != "external_done":
        replacement_id = receipt.get("replacement_id")
        if replacement_id is None:
            found = None if state else find_webshare_proxy(ip, key)
            earlier = None if found else already_replaced(ip, old.get("port"), key)
            if earlier:
                new_ip, new_port, fresh = earlier
                receipt = {"new_ip": new_ip, "new_port": new_port, "fresh": _replacement_details(fresh),
                           "already_replaced": True}
            else:
                if state:
                    raise WebshareError("The previous replacement has no confirmed outcome. Check Webshare before retrying.")
                if not found:
                    raise WebshareError(f"{ip} isn't one of your Webshare proxies.")
                if not proxy_operations.record(database, kind, proxy_id, "external_running", intent, start=True):
                    raise WebshareError("A replacement is already tracked for this proxy.")
                try:
                    replacement_id = int(_replace(ip, found.get("country_code"), key)["id"])
                except BaseException:
                    proxy_operations.record(database, kind, proxy_id, "needs_review", intent)
                    raise
                receipt = {"replacement_id": replacement_id, **_replacement_details(found)}
                proxy_operations.record(database, kind, proxy_id, "external_running", intent, receipt)
        if replacement_id is not None:
            _wait_for(replacement_id, key, sleep=sleep)
            new_ip, new_port = _replaced_with(replacement_id, ip, key)
            fresh = _replacement_details(find_webshare_proxy(new_ip, key) or {})
            fresh = {key: fresh.get(key) or receipt.get(key) for key in ("username", "password", "country_code")}
            receipt.update(new_ip=new_ip, new_port=new_port, fresh=fresh)
        proxy_operations.record(database, kind, proxy_id, "external_done", intent, receipt)
    with proxy_service._proxy_assignment_lock, database.transaction():
        state, current = proxy_operations.load(database, kind, proxy_id)
        if state == "settled":
            return current["result"]
        result = _adopt(old, receipt["new_ip"], receipt["new_port"], receipt["fresh"], {}, refresh=False)
        result["country_code"] = receipt.get("country_code") or receipt["fresh"].get("country_code")
        if receipt.get("already_replaced"):
            result["already_replaced"] = True
        proxy_operations.record(database, kind, proxy_id, "settled", intent, {"result": result})
    proxy_service.refresh_proxy_statuses([result["new_id"]])
    return result


def _replacement_details(proxy):
    return {key: proxy[key] for key in ("username", "password", "country_code") if proxy.get(key)}


def _adopt(old: dict, new_ip: str, new_port: int, fresh: dict, found: dict, *, refresh=True) -> dict:
    """Adds the new proxy to the pool as Available; the old one keeps its accounts, marked replaced."""
    proxy_id, ip = old["id"], old["host"]
    username = fresh.get("username") or found.get("username") or old.get("username") or ""
    password = fresh.get("password") or found.get("password") or old.get("password") or ""

    added = proxy_service.import_proxies_from_text(f"{new_ip}:{new_port}:{username}:{password}",
                                                   old.get("source_id"))["added_ids"]
    new_entry = (proxy_service.find_proxy(new_ip, new_port, username) if not added else
                 next((p for p in proxy_service.load_proxy_pool() if p["id"] == added[0]), None))
    if not new_entry:
        raise WebshareError(f"Webshare gave {new_ip}:{new_port}, but it couldn't be added to the pool.")
    new_id = new_entry["id"]
    proxy_service.update_proxy_metadata([new_id], type=old.get("type") or "socks5",
                                        replaced_from=f"{ip}:{old.get('port')}")
    if refresh:
        proxy_service.refresh_proxy_statuses([new_id])

    new_address = f"{new_ip}:{new_port}"
    accounts = proxy_service.holders(old)
    if accounts:
        proxy_service.update_proxy_metadata([proxy_id], replaced_by=new_id, replaced_by_address=new_address,
                                            replaced_at=_now())
    else:
        proxy_service.delete_proxy(proxy_id)
    return {"proxy_id": proxy_id, "old": f"{ip}:{old.get('port')}", "new": new_address, "new_id": new_id,
            "accounts": accounts}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ReplaceRun:
    """One run at a time, one proxy after another; the Proxies page polls `status()`."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state: dict | None = None

    def status(self) -> dict:
        with self._lock:
            if not self._state:
                return {"state": "idle"}
            return {**self._state, "results": [dict(r) for r in self._state["results"]]}

    def running(self) -> bool:
        with self._lock:
            return bool(self._state and self._state["state"] == "running")

    def start(self, proxy_ids: list[str], replace_fn=None, kind: str = "webshare") -> dict:
        """`kind` 'webshare' replaces IPs at Webshare; 'available' only moves accounts to other pool
        proxies (proxy_replace_move.move_to_available), so no Webshare key is needed."""
        ids = list(dict.fromkeys(proxy_ids))
        by_id = {p.get("id"): p for p in proxy_service.load_proxy_pool()}
        # Every selected proxy needs a Webshare source with a key before anything is replaced.
        for proxy_id in ids:
            if kind == "webshare" and proxy_id in by_id:
                key_for(by_id[proxy_id])
        with self._lock:
            if self._state and self._state["state"] == "running":
                raise RuntimeError("Proxies are already being replaced")
            self._state = {"run_id": uuid.uuid4().hex, "kind": kind, "state": "running", "started_at": _now(), "finished_at": None,
                           "total": len(ids), "done": 0, "running_id": None, "results": []}
        status = self.status()
        threading.Thread(target=self._run, args=(ids, replace_fn or replace_one),
                         daemon=True, name="webshare-replace").start()
        return status

    def _run(self, ids: list[str], replace_fn) -> None:
        for proxy_id in ids:
            with self._lock:
                self._state["running_id"] = proxy_id
            try:
                result = {**replace_fn(proxy_id), "error": None}
            except Exception as exc:  # One proxy failing never stops the others.
                result = {"proxy_id": proxy_id, "error": str(exc)}
            with self._lock:
                self._state["results"].append(result)
                self._state["done"] += 1
        with self._lock:
            self._state.update(state="finished", running_id=None, finished_at=_now())


runner = ReplaceRun()
