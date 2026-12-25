from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Body
from pydantic import BaseModel, Field, ConfigDict
from backend.services import proxy_groups, proxy_replace_move
from backend.models.profile import NetworkIntent
from backend.services.proxy_service import (
    load_proxy_pool,
    save_proxy_pool,
    import_proxies_from_text,
    delete_proxy,
    delete_proxies,
    refresh_proxy_geographies,
    refresh_proxy_geography,
    refresh_proxy_statuses,
    test_proxy_ping,
    check_proxy_speed,
    update_proxy_metadata,
    account_limit,
    limit_of,
    set_account_limit,
)
from backend.services import central_server, decodo_service, proxy_check, proxy_sources, proxy_usage, webshare_service

router = APIRouter(prefix="/api/proxies", tags=["proxies"])


class ProxySelection(BaseModel):
    proxy_ids: list[str] = Field(min_length=1, max_length=10000)


class ProxyGroupSelection(ProxySelection):
    group: str = Field(max_length=80)


class GroupName(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)


@router.get('/groups')
def get_proxy_groups():
    return proxy_groups.list_groups()


@router.post('/groups', status_code=201)
def create_proxy_group(request: GroupName):
    try:
        return {'name': proxy_groups.create_group(request.name)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put('/groups/{name:path}')
def rename_proxy_group(name: str, request: GroupName):
    try:
        return proxy_groups.rename_group(name, request.name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete('/groups/{name:path}')
def delete_proxy_group(name: str):
    try:
        return proxy_groups.delete_group(name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/set-group")
def set_proxy_group(request: ProxyGroupSelection):
    raise HTTPException(status_code=409, detail=proxy_groups.AUTOMATIC_FOLDER_MESSAGE)


@router.post("/{proxy_id}/speed-test")
def measure_saved_proxy_speed(proxy_id: str):
    return test_network_speed(NetworkIntent(mode="pool", proxy_id=proxy_id))


@router.post("/speed-test")
def test_network_speed(intent: NetworkIntent):
    """Measure a selected proxy without reserving it or creating a profile."""
    if intent.mode == "direct":
        raise HTTPException(status_code=400, detail="Select a proxy to test its speed")
    if intent.mode == "pool":
        # A pool proxy gets the full check (quick check, timed samples, rating), saved on the proxy.
        try:
            return proxy_check.check_one(intent.proxy_id)["speed_test"]
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Selected proxy does not exist") from exc
    else:
        network = {"mode": "custom", "proxy_host": intent.host, "proxy_port": intent.port,
                   "proxy_type": "socks5", "proxy_user": intent.username, "proxy_pass": intent.password}
    try:
        latency = test_proxy_ping(network["proxy_host"], network["proxy_port"])
        download = check_proxy_speed(network, "download")
        upload = check_proxy_speed(network, "upload")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"latency": latency, "download": download, "upload": upload,
            "last_checked": datetime.now(timezone.utc).isoformat()}


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # None checks the whole pool.
    proxy_ids: list[str] | None = Field(default=None, max_length=10000)
    # Also check proxies checked in the last 24 hours.
    force: bool = False


@router.post("/check", status_code=202)
def start_proxy_check(request: CheckRequest):
    if webshare_service.runner.running():
        raise HTTPException(status_code=409, detail="Wait for the Webshare replacement to finish first.")
    try:
        return proxy_check.runner.start(request.proxy_ids, request.force)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/check")
def proxy_check_status():
    return proxy_check.runner.status()


@router.post("/check/stop")
def stop_proxy_check():
    return proxy_check.runner.stop()


@router.post("/delete-selected")
def remove_selected_proxies(request: ProxySelection):
    return delete_proxies(request.proxy_ids)

@router.get("")
def get_proxies():
    # Each entry carries its limit and source, so pickers can show "2/3 accounts" and group by
    # source without another request.
    limit = account_limit()
    sources = {s["id"]: s for s in proxy_sources.list_public()}
    out = []
    for proxy in load_proxy_pool():
        source = sources.get(proxy.get("source_id")) or sources[proxy_sources.DEFAULT_ID]
        out.append({**proxy, "account_limit": limit_of(proxy, limit), "source_id": source["id"],
                    "source_name": source["name"], "source_use_on": source["use_on"]})
    return out


class ProxySettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    accounts_per_proxy: int | None = None


def _settings():
    return {"accounts_per_proxy": account_limit()}


@router.get("/settings")
def get_proxy_settings():
    return _settings()


@router.put("/settings")
def update_proxy_settings(request: ProxySettings):
    try:
        if request.accounts_per_proxy is not None:
            set_account_limit(request.accounts_per_proxy)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _settings()


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str | None = Field(default=None, max_length=200)
    provider: str | None = None
    protocol: str | None = None
    # null follows the global Accounts per proxy.
    accounts_per_proxy: int | None = None
    use_on: str | None = None
    # Never sent back. On an update, null keeps the saved key and "" removes it.
    api_key: str | None = Field(default=None, max_length=200)


def _source_changes(request: SourceRequest) -> dict:
    sent = request.model_dump(exclude_unset=True)
    return {k: v for k, v in sent.items() if v is not None or k in ("accounts_per_proxy", "api_key")}


@router.get("/sources")
def list_proxy_sources():
    return proxy_sources.list_public()


@router.post("/sources", status_code=201)
def create_proxy_source(request: SourceRequest):
    try:
        return proxy_sources.create(_source_changes(request))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/sources/{source_id}")
def update_proxy_source(source_id: str, request: SourceRequest):
    try:
        updated = proxy_sources.update(source_id, _source_changes(request))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    proxy_usage.forget(source_id)
    return updated


@router.get("/sources/{source_id}/usage")
def proxy_source_usage(source_id: str, refresh: bool = False):
    """Bandwidth this billing period for a Webshare source, against its plan's limit. Refresh also
    reads new per-proxy activity in the background."""
    try:
        usage = proxy_usage.source_usage(source_id, refresh=refresh)
    except webshare_service.WebshareError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if refresh:
        proxy_usage.sync_soon()
    return usage


@router.get("/usage")
def proxies_usage(days: int = 7):
    """Bandwidth per proxy IP over the last `days` days, summed from Webshare's activity."""
    if days not in (1, 7, 30, 90):
        raise HTTPException(status_code=422, detail="Choose 1, 7, 30 or 90 days.")
    return proxy_usage.proxy_usage(days)


@router.delete("/sources/{source_id}")
def delete_proxy_source(source_id: str):
    try:
        proxy_sources.delete(source_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"success": True}


class ReplaceRequest(ProxySelection):
    # Also stop each proxy's accounts first and move them to the new proxy (proxy_replace_move).
    move_accounts: bool = False


def _move_pc(profile_id: str, proxy_id: str) -> None:
    from backend.models.profile import ProfileUpdateRequest
    from backend.routers.profiles import update_profile
    update_profile(profile_id, ProfileUpdateRequest(network=NetworkIntent(mode="pool", proxy_id=proxy_id)))


@router.post("/webshare/replace", status_code=202)
def start_webshare_replace(request: ReplaceRequest):
    replace_fn = (lambda proxy_id: proxy_replace_move.replace_and_move(proxy_id, _move_pc)) if request.move_accounts else None
    return _start_run(request.proxy_ids, replace_fn, "webshare")


@router.post("/move-to-available", status_code=202)
def start_move_to_available(request: ProxySelection):
    """Stops the accounts on each selected proxy and moves them to other pool proxies with room.
    Nothing is replaced at Webshare; the old proxies stay in the pool, empty."""
    selected = frozenset(request.proxy_ids)
    return _start_run(request.proxy_ids,
                      lambda proxy_id: proxy_replace_move.move_to_available(proxy_id, _move_pc, selected), "available")


def _start_run(proxy_ids: list[str], replace_fn, kind: str):
    if proxy_check.runner.status().get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the proxy check to finish first.")
    try:
        return webshare_service.runner.start(proxy_ids, replace_fn, kind)
    except webshare_service.WebshareError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/sources/{source_id}/sync")
def sync_proxy_source(source_id: str):
    """Adds the source's Webshare proxies that aren't in the pool yet, then checks the new ones."""
    if webshare_service.runner.running():
        raise HTTPException(status_code=409, detail="Wait for the Webshare replacement to finish first.")
    if proxy_check.runner.status().get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the proxy check to finish first.")
    if proxy_sources.exists(source_id) and proxy_sources.get(source_id)["provider"] == "central":
        try:
            return _with_status(central_server.sync_source(source_id))
        except central_server.CentralError as exc:
            raise HTTPException(status_code=_central_status(exc), detail=str(exc)) from exc
    try:
        result = webshare_service.sync_source(source_id)
    except webshare_service.WebshareError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _with_status(result)


def _central_status(exc: central_server.CentralError) -> int:
    return 400 if exc.status in (401, 403) else exc.status if 400 <= exc.status < 600 else 400


class LeaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Auto mode: `count` free names in `city`. Picked: the `names`. Servers without names: `count`, `country?`.
    count: int | None = Field(default=None, ge=1, le=central_server.MAX_LEASES_PER_REQUEST)
    country: str | None = Field(default=None, max_length=2)
    city: str | None = Field(default=None, max_length=5)
    names: list[str] | None = Field(default=None, max_length=central_server.MAX_LEASES_PER_REQUEST)


@router.post("/sources/{source_id}/lease")
def lease_central_proxies(source_id: str, request: LeaseRequest):
    """Leases new proxies for this PC from the central server into a central source, then checks them."""
    if proxy_check.runner.status().get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the proxy check to finish first.")
    try:
        return _with_status(central_server.lease_proxies(source_id, request.count, request.country,
                                                          city=request.city, picked=request.names))
    except central_server.CentralError as exc:
        raise HTTPException(status_code=_central_status(exc), detail=str(exc)) from exc


class DecodoPortsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(default=decodo_service.DEFAULT_HOST, max_length=100)
    port_from: int
    port_to: int
    username: str = Field(max_length=200)
    password: str = Field(max_length=200)


@router.post("/sources/{source_id}/decodo-ports")
def add_decodo_ports(source_id: str, request: DecodoPortsRequest):
    """Adds one proxy per port of a Decodo ISP endpoint to a Decodo source, after checking the
    login through the first new port, then checks the new ones."""
    if proxy_check.runner.status().get("state") == "running":
        raise HTTPException(status_code=409, detail="Wait for the proxy check to finish first.")
    try:
        result = decodo_service.add_ports(source_id, request.host, request.port_from, request.port_to,
                                          request.username, request.password)
    except decodo_service.DecodoError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _with_status(result)


class ProxyMove(BaseModel):
    proxy_ids: list[str] = Field(min_length=1, max_length=5000)


@router.post("/sources/{source_id}/move-proxies")
def move_proxies_into_source(source_id: str, request: ProxyMove):
    """Moves proxies this source's Webshare account lists out of the manual source they sit in.
    Only their source changes: accounts keep their proxies and nothing is replaced."""
    if webshare_service.runner.running():
        raise HTTPException(status_code=409, detail="Wait for the Webshare replacement to finish first.")
    try:
        return webshare_service.move_into_source(source_id, request.proxy_ids)
    except webshare_service.WebshareError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _with_status(result: dict) -> dict:
    added_ids = result.pop("added_ids", [])
    status = refresh_proxy_statuses(added_ids) if added_ids else {
        "online": 0, "offline": 0, "geo_checked": 0, "geo_failed": 0,
    }
    return {
        **result,
        # The new pool entries, so a form that leased one proxy can use it right away.
        "added_ids": added_ids,
        "status_checked": status.get("total", 0),
        "online": status["online"],
        "offline": status["offline"],
        "geo_checked": status["geo_checked"],
        "geo_failed": status["geo_failed"],
    }


@router.get("/webshare/replace")
def webshare_replace_status():
    return webshare_service.runner.status()

@router.post("/import")
def import_proxies(payload: dict = Body(...)):
    text = payload.get("text")
    if not text or not isinstance(text, str):
        raise HTTPException(status_code=400, detail="No proxy text provided")
    source_id = payload.get("source_id") or proxy_sources.DEFAULT_ID
    if not isinstance(source_id, str):
        raise HTTPException(status_code=422, detail="Choose a proxy source")
    if proxy_sources.exists(source_id) and proxy_sources.uses_api(proxy_sources.get(source_id)):
        raise HTTPException(status_code=409, detail=proxy_sources.import_message(proxy_sources.get(source_id)))
    try:
        result = import_proxies_from_text(text, source_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _with_status(result)


@router.post("/refresh-status")
def refresh_all_proxy_statuses():
    proxy_ids = [proxy["id"] for proxy in load_proxy_pool()]
    return refresh_proxy_statuses(proxy_ids)

@router.post("/{proxy_id}/test")
def test_proxy(proxy_id: str):
    pool = load_proxy_pool()
    proxy = next((p for p in pool if p.get("id") == proxy_id), None)
    if not proxy:
        raise HTTPException(status_code=404, detail="Proxy not found")

    test_res = test_proxy_ping(proxy["host"], proxy["port"])
    checked_at = datetime.now(timezone.utc).isoformat()
    saved = update_proxy_metadata([proxy_id], latency_ms=test_res.get("latency_ms"), last_checked=checked_at)
    if not saved['updated_ids']:
        raise HTTPException(status_code=404, detail="Proxy removed during test")
    current = next(p for p in load_proxy_pool() if p['id'] == proxy_id)
    return {**current, "test": test_res}


@router.post("/{proxy_id}/geo-check")
def geo_check_proxy(proxy_id: str):
    try:
        return refresh_proxy_geography(proxy_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/geo-check-all")
def geo_check_all_proxies():
    proxy_ids = [proxy["id"] for proxy in load_proxy_pool()]
    result = refresh_proxy_geographies(proxy_ids)
    return {"checked": result["checked"], "failed": result["failed"]}

@router.delete("/{proxy_id}")
def remove_proxy(proxy_id: str):
    try:
        deleted = delete_proxy(proxy_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Proxy not found")
    return {"success": True}
