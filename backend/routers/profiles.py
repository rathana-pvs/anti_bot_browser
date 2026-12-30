import logging
import secrets
import shutil
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import time
import uuid

from fastapi import APIRouter, Body, File, HTTPException, Query, Request, UploadFile
from backend.http_cache import etag_json
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field
from backend.stores import accounts as account_store
from backend.services.profile_groups import list_groups, create_group, rename_group, delete_group
from backend.services import account_activity, account_hold, proxy_change
from backend.services.account_health import DAILY_POST_LIMITS, OVERRIDE_STAGES, current_health
from backend.services.queue_service import load_posting_queue

from backend.config import CPU_THREADS, DATA_DIR, PROFILES_DIR, TOTAL_MEMORY_GB, FALLBACK_TIMEZONE, get_host_timezone
from backend.models.profile import NetworkIntent, ProfileCreateRequest, ProfileUpdateRequest
from backend.services.docker_service import (
    get_container_stats, get_container_status, get_container_statuses, get_profile_disk_usage,
    paste_text_to_container, remove_container, run_profile_action,
)
from backend.services import android_network, android_ownership, container_files
from backend.modules.phone_manager import library
from backend.services.android_devices import ANDROID_RUNTIME, NAME_FROM_FACEBOOK, save_identity_notes
from backend.services.evidence_cleanup import clean_profile_evidence
from backend.services.profile_service import (
    PROFILE_ID_RE, PROFILE_SCHEMA_VERSION, allocate_profile_identity,
    compatibility_fingerprint, creation_lock, migrate_profile,
    profile_defaults, resolve_requested_environment, utc_now, validate_timezone,
)
from backend.services.proxy_service import assign_proxy_by_id, release_proxy, load_proxy_pool, lookup_proxy_geography, test_proxy_ping, check_facebook_response, check_proxy_speed


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/profiles", tags=["profiles"])


def _profile_dir(profile_id: str) -> Path:
    if not PROFILE_ID_RE.fullmatch(profile_id):
        raise HTTPException(status_code=400, detail="Invalid profile id")
    return PROFILES_DIR / profile_id


def _default_account(account: dict | None = None) -> dict:
    value = {
        "platform": "facebook", "email": "", "notes": "",
        "warming_start_date": None, "warming_complete": False,
        "warming_week": 1, "posts_today": 0, "last_post_date": None,
        "stage_override": None,
    }
    value.update(account or {})
    return value


def _validated_resources(resources: dict) -> dict:
    cpu_limit = float(resources["cpu_limit"])
    memory_mb = int(resources["memory_mb"])
    if cpu_limit > CPU_THREADS:
        raise ValueError(f"CPU limit cannot exceed host capacity ({CPU_THREADS} threads)")
    host_memory_mb = TOTAL_MEMORY_GB * 1024
    if memory_mb > host_memory_mb:
        raise ValueError(f"Memory limit cannot exceed host capacity ({host_memory_mb} MiB)")
    return {"cpu_limit": cpu_limit, "memory_mb": memory_mb}


def _proxy_timezone(network: dict) -> str | None:
    """Use the exit IP, never cached geography or the proxy endpoint's IP."""
    try:
        geo = lookup_proxy_geography({
            "host": network.get("proxy_host"), "port": network.get("proxy_port"),
            "username": network.get("proxy_user"), "password": network.get("proxy_pass"),
        })
        return validate_timezone(geo["timezone"])
    except Exception:
        return None


def _saved_exit_timezone(proxy: dict) -> str | None:
    """The timezone the Proxies page measured through this proxy's exit IP, so creating an
    account does not test the proxy again. Stored or endpoint-IP geography is never trusted."""
    if proxy.get("geo_source") != "proxy_exit_lookup":
        return None
    try:
        return validate_timezone(proxy.get("timezone"))
    except Exception:
        return None


def _network_from_intent(profile_id: str, intent: dict) -> tuple[dict, str | None]:
    mode = intent["mode"]
    if mode == "direct":
        release_proxy(profile_id)
        return {
            "mode": "direct", "proxy_id": None, "proxy_type": "socks5",
            "proxy_host": "", "proxy_port": None, "proxy_user": "", "proxy_pass": "",
        }, None
    if mode == "pool":
        proxy = assign_proxy_by_id(profile_id, str(intent["proxy_id"]), surface="pc")
        network = {
            "mode": "pool", "proxy_id": proxy["id"],
            "proxy_type": proxy.get("type") or "socks5",
            "proxy_host": proxy["host"], "proxy_port": int(proxy["port"]),
            "proxy_user": proxy.get("username") or "",
            "proxy_pass": proxy.get("password") or "",
        }
        saved = _saved_exit_timezone(proxy)
        if saved:
            return network, saved
    else:
        release_proxy(profile_id)
        network = {
            "mode": "custom", "proxy_id": None, "proxy_type": "socks5",
            "proxy_host": str(intent["host"]).strip(), "proxy_port": int(intent["port"]),
            "proxy_user": str(intent.get("username") or "").strip(),
            "proxy_pass": str(intent.get("password") or ""),
        }
    return network, _proxy_timezone(network)


def _environment_for_network(requested: dict, network: dict, proxy_timezone: str | None) -> dict:
    value = deepcopy(requested)
    if network["mode"] != "direct":
        if proxy_timezone:
            value.update(timezone_policy="proxy", timezone=proxy_timezone)
        elif value.get("timezone_policy") != "manual":
            # An unavailable lookup must require an explicit manual confirmation.
            value.update(timezone_policy="proxy", timezone=None)
    return value


class GroupCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)


@router.get("/groups")
def get_profile_groups():
    return list_groups()


@router.get("/health")
def get_profile_health():
    """Each account's health stage, worked out from its activity history."""
    return {"profiles": current_health(), "daily_limits": DAILY_POST_LIMITS}


@router.post("/groups", status_code=201)
def add_profile_group(request: GroupCreateRequest):
    try:
        return {"name": create_group(request.name)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put("/groups/{name:path}")
def rename_profile_group(name: str, request: GroupCreateRequest):
    try:
        return rename_group(name, request.name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/groups/{name:path}")
def delete_profile_group(name: str):
    try:
        return delete_group(name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/detect-timezone")
def detect_network_timezone(intent: NetworkIntent):
    defaults = profile_defaults()
    if intent.mode == "direct":
        return {"detected": defaults["host_timezone_detected"],
                "timezone": defaults["default_environment"]["timezone"],
                "source": "host", "timezone_options": defaults["timezone_options"]}
    if intent.mode == "pool":
        proxy = next((p for p in load_proxy_pool() if p["id"] == intent.proxy_id), None)
        if not proxy:
            raise HTTPException(status_code=404, detail="Selected proxy does not exist")
        saved = _saved_exit_timezone(proxy)
        if saved:
            return {"detected": True, "timezone": saved, "source": "proxy",
                    "timezone_options": defaults["timezone_options"], "fallback_timezone": FALLBACK_TIMEZONE}
        network = {"proxy_host": proxy["host"], "proxy_port": proxy["port"],
                   "proxy_user": proxy.get("username"), "proxy_pass": proxy.get("password")}
    else:
        network = {"proxy_host": intent.host, "proxy_port": intent.port,
                   "proxy_user": intent.username, "proxy_pass": intent.password}
    timezone_name = _proxy_timezone(network)
    return {"detected": timezone_name is not None,
            "timezone": timezone_name or FALLBACK_TIMEZONE,
            "source": "proxy", "timezone_options": defaults["timezone_options"],
            "fallback_timezone": FALLBACK_TIMEZONE}


@router.get("/defaults")
def get_profile_defaults():
    return profile_defaults()


@router.get("")
def list_profiles(request: Request):
    # Several windows poll this; an unchanged list comes back as 304 with no body.
    return etag_json(request, _profile_list())


def _profile_list() -> list[dict]:
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    profiles = []
    # One docker call for every account: one call each took minutes while a
    # scheduled batch was starting several containers.
    statuses = get_container_statuses()
    for entry, data in account_store.inventory(PROFILES_DIR):
        if entry.name == "shared_media":
            continue
        try:
            data, _ = migrate_profile(data, entry)
            profile_id = data.get("id", entry.name)
            data["status"] = statuses.get(profile_id, "stopped") if statuses is not None else get_container_status(profile_id)
            stats = get_container_stats(f"isolated_{profile_id}")
            if stats:
                data["cpu_usage"] = stats.get("cpu")
                data["ram_usage"] = stats.get("mem")
            elif data["status"] == "running":
                data["cpu_usage"] = "0.0%"
                data["ram_usage"] = "Active"
            disk = get_profile_disk_usage(profile_id)
            if disk:
                data["disk_usage"] = disk
            from backend.services import facebook_page, live_service
            data["facebook_page"] = facebook_page.load(profile_id)
            try:
                live_service.launch_settings(profile_id, config=data)
                data["live"] = {"configured": True}
            except (ValueError, FileNotFoundError):
                data["live"] = {"configured": False}
            profiles.append(data)
        except Exception as exc:
            print(f"Error parsing config for {entry.name}: {exc}")
    profiles.sort(key=lambda item: item.get("id", ""))
    return profiles


@router.post("", status_code=201)
def create_profile(request: ProfileCreateRequest):
    with creation_lock():
        profile_id, vnc_port, ws_port = allocate_profile_identity()
        profile_dir = _profile_dir(profile_id)
        if account_store.exists(profile_dir):
            raise HTTPException(status_code=409, detail="Allocated profile id already exists")
        proxy_reserved = False
        try:
            network, proxy_timezone = _network_from_intent(profile_id, request.network.model_dump())
            proxy_reserved = network["mode"] == "pool"
            requested = resolve_requested_environment(
                _environment_for_network(request.requested_environment.model_dump(), network, proxy_timezone),
                network_mode=network["mode"], proxy_timezone=proxy_timezone,
            )
            profile = {
                "schema_version": PROFILE_SCHEMA_VERSION, "configuration_revision": 1,
                "id": profile_id, "name": request.name.strip(), "group": request.group, "status": "stopped",
                "created_at": utc_now(), "updated_at": utc_now(),
                "network": network, "requested_environment": requested,
                "effective_environment": None, "observed_environment": None,
                "restart_required": False,
                "resources": _validated_resources(request.resources.model_dump()),
                "effective_resources": None,
                "behavior_mode": request.behavior_mode,
                "behavior_seed": secrets.randbits(63) or 1,
                "automation": request.automation.model_dump(),
                "fingerprint": compatibility_fingerprint(requested),
                "container": {
                    "id": None, "vnc_port": vnc_port, "ws_port": ws_port,
                    "volume_path": f"profiles/{profile_id}/chrome_data",
                },
                "account": _default_account(request.account),
            }
            (profile_dir / "chrome_data").mkdir(parents=True, exist_ok=False)
            account_store.write(profile_dir, profile)
            return profile
        except HTTPException:
            if proxy_reserved:
                release_proxy(profile_id)
            raise
        except Exception as exc:
            if proxy_reserved:
                release_proxy(profile_id)
            if profile_dir.exists() and not account_store.exists(profile_dir):
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc


class MoveToFolderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    profile_ids: list[str] = Field(min_length=1, max_length=2000)
    group: str = Field(max_length=80)  # "" moves them out of their folder


@router.post("/move-to-folder")
def move_to_folder(request: MoveToFolderRequest):
    """Moves many accounts at once. Nothing moves when one is missing or sits on a phone another PC manages.
    Phones take the new folders in the background, so the move does not wait on them."""
    accounts = []
    for profile_id in dict.fromkeys(request.profile_ids):
        profile_dir = _profile_dir(profile_id)
        if not account_store.exists(profile_dir):
            raise HTTPException(status_code=404, detail=f"Profile not found: {profile_id}")
        config, _ = migrate_profile(account_store.read(profile_dir), profile_dir)
        if config.get("group", "") != request.group:
            accounts.append((profile_id, profile_dir, config))
    phones = {config["runtime"]["device_serial"] for _, _, config in accounts
              if (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME}
    for serial in phones:  # one check per phone; the phone keeps each account's folder
        try:
            android_ownership.ensure_primary_offline_safe(serial)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    on_phones = []
    for profile_id, profile_dir, _ in accounts:
        # Read again at write time, under the lock phone code saves with: a job opening a phone account may
        # have saved its checks since the read above, and only the folder changes here.
        with android_network._write_lock:
            config, _ = migrate_profile(account_store.read(profile_dir), profile_dir)
            config["group"] = request.group
            config["configuration_revision"] = int(config.get("configuration_revision") or 1) + 1
            config["updated_at"] = utc_now()
            account_store.write(profile_dir, config)
        if (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME:
            on_phones.append(profile_id)
    if on_phones:
        android_ownership.sync_details_in_background(on_phones)
    return {"moved": [profile_id for profile_id, _, _ in accounts], "group": request.group}


EXPORT_WORK_DIR = DATA_DIR / "profile_exports"
IMPORT_WORK_DIR = DATA_DIR / "profile_imports"


def _clear_stale(directory: Path, older_than_s: float = 6 * 3600) -> None:
    """Exports a closed window never collected, and imports a crash left half done."""
    if not directory.is_dir():
        return
    cutoff = time.time() - older_than_s
    for entry in directory.iterdir():
        try:
            if entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True) if entry.is_dir() else entry.unlink(missing_ok=True)
        except OSError:
            continue


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Put the account left on this PC on hold, so it never runs on both PCs at once.
    hold: bool = True
    # The desktop app saves into Downloads; a browser on another machine downloads the file instead.
    save_to_downloads: bool = False


@router.post("/import", status_code=201)
async def import_profile(file: UploadFile = File(...)):
    """Creates a new account on this PC from a file exported on another PC."""
    from backend.services import profile_transfer
    _clear_stale(IMPORT_WORK_DIR)
    work = IMPORT_WORK_DIR / uuid.uuid4().hex
    work.mkdir(parents=True)
    try:
        upload = work / "upload"
        with upload.open("wb") as out:
            await run_in_threadpool(shutil.copyfileobj, file.file, out, 1024 * 1024)
        plain = await run_in_threadpool(profile_transfer.open_package, upload)
        return await run_in_threadpool(profile_transfer.import_package, plain)
    except ValueError as exc:  # TransferError, or the proxy refused by its per-proxy limit
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await run_in_threadpool(shutil.rmtree, work, True)


@router.post("/{profile_id}/export")
async def export_profile(profile_id: str, request: ExportRequest):
    """Saves the account as one file to import on another PC. The browser must be stopped."""
    from backend.services import container_lifecycle, profile_transfer
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    if await run_in_threadpool(get_container_status, profile_id) != "stopped":
        raise HTTPException(status_code=409, detail="Stop the browser before exporting, so its login is saved completely.")
    try:
        # The same claim the scheduler takes, so no post or warming visit starts the browser mid-copy.
        token = container_lifecycle.acquire(profile_id, f"profile_export_{uuid.uuid4().hex[:12]}")
    except RuntimeError:
        raise HTTPException(status_code=409, detail="The account is busy with a job. Export it when the job ends.") from None
    _clear_stale(EXPORT_WORK_DIR)

    async def _no_stop(_profile_id):
        return {"stopped": False}

    try:
        path, filename = await run_in_threadpool(
            profile_transfer.build_export, profile_id, EXPORT_WORK_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await container_lifecycle.release(profile_id, token, _no_stop)
    if request.hold:
        _set_hold(profile_id, "Moved to another PC")
    if not request.save_to_downloads:
        return FileResponse(path, filename=filename, media_type="application/octet-stream",
                            background=BackgroundTask(path.unlink, missing_ok=True))
    try:
        folder = profile_transfer.downloads_dir()
        folder.mkdir(parents=True, exist_ok=True)
        destination = profile_transfer.free_path(folder, filename)
        await run_in_threadpool(shutil.move, str(path), str(destination))
    except OSError as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Could not save the file to Downloads: {exc}") from exc
    return {"path": str(destination), "filename": destination.name, "size": destination.stat().st_size,
            "on_hold": request.hold}


@router.put("/{profile_id}")
def update_profile(profile_id: str, request: ProfileUpdateRequest):
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    existing = account_store.read(profile_dir)
    existing, _ = migrate_profile(existing, profile_dir)
    original = deepcopy(existing)
    android = (existing.get("runtime") or {}).get("kind") == ANDROID_RUNTIME
    if android and any(value is not None for value in (
            request.network, request.requested_environment, request.resources, request.automation)):
        raise HTTPException(status_code=400, detail="Network, environment, resources and automation are not editable for Android phone profiles yet.")
    if request.network is not None and proxy_change.network_changes(existing.get("network"), request.network.model_dump()):
        reason = proxy_change.running_reason(profile_id, existing)
        if reason:
            raise HTTPException(status_code=409, detail=reason)
    phone_details_changed = android and any(
        value is not None and value != existing.get(key) for key, value in (("name", request.name), ("group", request.group)))
    if phone_details_changed:
        # The phone keeps each account's name and folder; only its primary PC may change them.
        try:
            android_ownership.ensure_primary_offline_safe(existing["runtime"]["device_serial"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        if request.group is not None:
            existing["group"] = request.group
        if request.name is not None:
            if request.name.strip() != existing.get("name"):
                # A name someone chose is kept: the Facebook name no longer replaces it.
                (existing.get("account") or {}).pop(NAME_FROM_FACEBOOK, None)
            existing["name"] = request.name.strip()
        proxy_timezone = None
        if request.network is not None:
            existing["network"], proxy_timezone = _network_from_intent(
                profile_id, request.network.model_dump()
            )
        if request.requested_environment is not None or request.network is not None:
            requested_input = (
                request.requested_environment.model_dump()
                if request.requested_environment is not None
                else deepcopy(existing["requested_environment"])
            )
            if request.network is None and existing["network"]["mode"] != "direct":
                proxy_timezone = _proxy_timezone(existing["network"])
            existing["requested_environment"] = resolve_requested_environment(
                _environment_for_network(requested_input, existing["network"], proxy_timezone), network_mode=existing["network"]["mode"],
                proxy_timezone=proxy_timezone,
            )
            existing["fingerprint"] = compatibility_fingerprint(
                existing["requested_environment"], existing.get("fingerprint")
            )
        if request.account is not None:
            override = request.account.get("stage_override")
            if override not in (None, "", *OVERRIDE_STAGES):
                raise ValueError("Account stage must be automatic, new, warming_up or ready")
            changes = {key: value for key, value in request.account.items() if key not in account_hold.SERVER_KEYS}
            if "notes" in changes:
                changes["notes"] = library.clean_notes(changes["notes"])
            existing["account"] = {**existing.get("account", {}), **changes}
        if request.resources is not None:
            existing["resources"] = _validated_resources(request.resources.model_dump())
        if request.behavior_mode is not None:
            existing["behavior_mode"] = request.behavior_mode
        if request.automation is not None:
            existing["automation"] = request.automation.model_dump()
        runtime_changed = (
            original.get("network") != existing.get("network")
            or original.get("requested_environment") != existing.get("requested_environment")
            or original.get("resources") != existing.get("resources")
        )
        if request.network is not None and account_hold.proxy_changed(original.get("network"), existing["network"]):
            pool = {p.get("id"): p for p in load_proxy_pool()}
            before_network = original.get("network") or {}
            # A direct connection is this PC's own place.
            before_zone = (get_host_timezone() if before_network.get("mode") == "direct"
                           else (original.get("requested_environment") or {}).get("timezone"))
            now = datetime.now(timezone.utc)
            account_hold.note_proxy_change(
                existing, now,
                account_hold.place_of(before_network, pool, before_zone),
                account_hold.place_of(existing["network"], pool, (existing.get("requested_environment") or {}).get("timezone")),
                account_activity.last_active(profile_id, original, now))
        existing["configuration_revision"] = int(existing.get("configuration_revision") or 1) + 1
        existing["updated_at"] = utc_now()
        if runtime_changed:
            existing["restart_required"] = True
        account_store.write(profile_dir, existing)
        if phone_details_changed:
            android_ownership.try_sync_details(profile_id)
        account = existing.get("account") or {}
        if account.get("facebook_uid") and account.get("notes", "") != (original.get("account") or {}).get("notes", ""):
            # The note is about the Facebook identity: its backups and its next account keep it.
            try:
                save_identity_notes(account["facebook_uid"], account.get("notes"), except_profile=profile_id)
            except Exception:  # the account's own note is saved; the identity's catches up on the next save
                logger.exception("Could not keep the note on identity %s", account["facebook_uid"])
        return existing
    except Exception as exc:
        previous = original.get("network") or {}
        from backend.services.proxy_service import restore_hold
        restore_hold(profile_id, previous.get("proxy_id") if previous.get("mode") == "pool" else None)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ProxyChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    proxy_id: str = Field(min_length=1, max_length=120)


@router.get("/{profile_id}/proxy-change")
def proxy_change_options(profile_id: str):
    if not account_store.exists(_profile_dir(profile_id)):
        raise HTTPException(status_code=404, detail="Profile not found")
    return proxy_change.options(profile_id)


@router.post("/{profile_id}/proxy-change")
def change_proxy(profile_id: str, request: ProxyChangeRequest):
    """Moves the account to another pool proxy, by hand and never while it runs."""
    if not account_store.exists(_profile_dir(profile_id)):
        raise HTTPException(status_code=404, detail="Profile not found")
    try:
        proxy_change.change(profile_id, request.proxy_id, lambda pid, proxy_id: update_profile(
            pid, ProfileUpdateRequest(network=NetworkIntent(mode="pool", proxy_id=proxy_id))))
    except proxy_change.AccountRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return proxy_change.options(profile_id)


class HoldRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    note: str = Field(default="", max_length=120)


def _set_hold(profile_id: str, note: str | None) -> dict:
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    config, _ = migrate_profile(account_store.read(profile_dir), profile_dir)
    now = datetime.now(timezone.utc)
    if note is None:
        account_hold.release(config, now)
    else:
        account_hold.hold(config, note, now)
    config["updated_at"] = utc_now()
    account_store.write(profile_dir, config)
    return config


@router.post("/{profile_id}/hold")
def hold_profile(profile_id: str, request: HoldRequest):
    """Stop everything automatic on this account until the hold is released."""
    config = _set_hold(profile_id, request.note)
    from backend.services import auto_warming
    # A running warming visit ends at its next safe point; a post already publishing finishes.
    if any(visit.get("profile_id") == profile_id for visit in auto_warming.running_visits(load_posting_queue())):
        auto_warming.request_yield(profile_id, "on_hold")
    return config


@router.post("/{profile_id}/release")
def release_profile(profile_id: str):
    return _set_hold(profile_id, None)


@router.post("/{profile_id}/attention-cleared")
def clear_phone_attention(profile_id: str):
    """"I fixed it on the phone": clears a phone account's Facebook check from its stage without a visit.
    Nothing is checked; the next job that meets the check flags the account again."""
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    config, _ = migrate_profile(account_store.read(profile_dir), profile_dir)
    if (config.get("runtime") or {}).get("kind") != ANDROID_RUNTIME:
        raise HTTPException(status_code=400, detail="Use Check now on PC accounts.")
    config.setdefault("account", {})["attention_cleared_at"] = datetime.now(timezone.utc).isoformat()
    config["updated_at"] = utc_now()
    account_store.write(profile_dir, config)
    return config


@router.post("/{profile_id}/check")
async def check_profile(profile_id: str):
    """Check now: one short read-only visit that confirms a fixed account."""
    from backend.services import account_check
    from backend.services.automation_service import dispatch_pending_queue
    from backend.services.queue_service import save_posting_queue, with_queue_claim_lock
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    config = account_store.read(profile_dir)
    if (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME:
        raise HTTPException(status_code=400, detail="Phone accounts can't be checked yet.")
    if account_hold.on_hold(config):
        raise HTTPException(status_code=409, detail="Release the hold first; nothing automatic runs on an account on hold.")

    def enqueue():
        queue = load_posting_queue()
        existing = account_check.open_check(queue, profile_id)
        if existing:
            return existing, False
        execution = account_check.add_check(queue, profile_id, datetime.now(timezone.utc))
        if not save_posting_queue(queue):
            raise HTTPException(status_code=500, detail="Could not save the check")
        return execution, True

    import asyncio
    for attempt in range(10):
        try:
            execution, created = await asyncio.to_thread(with_queue_claim_lock, enqueue)
            break
        except RuntimeError as error:
            # The dispatcher holds the queue lock only briefly.
            if str(error) != "queue_claim_in_progress" or attempt == 9:
                raise HTTPException(status_code=503, detail="The queue is busy; try again in a moment.") from error
            await asyncio.sleep(0.3)
    if created:
        asyncio.create_task(dispatch_pending_queue())
    return {"execution_id": execution["execution_id"], "status": execution["status"], "created": created}


@router.post("/{profile_id}/proxy-latency")
def check_profile_proxy_latency(profile_id: str):
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    network = account_store.read(profile_dir).get("network") or {}
    host, port = network.get("proxy_host"), network.get("proxy_port")
    if not host or not port or network.get("mode") == "direct":
        raise HTTPException(status_code=400, detail="This profile uses a direct connection")
    result = test_proxy_ping(host, port)
    return {**result, "last_checked": utc_now()}


@router.post("/{profile_id}/facebook-response")
def check_profile_facebook_response(profile_id: str):
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    network = account_store.read(profile_dir).get("network") or {}
    try:
        return {**check_facebook_response(network), "last_checked": utc_now()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{profile_id}/proxy-speed")
def check_profile_proxy_speed(profile_id: str, direction: Literal["download", "upload"] = Query(...)):
    profile_dir = _profile_dir(profile_id)
    if not account_store.exists(profile_dir):
        raise HTTPException(status_code=404, detail="Profile not found")
    network = account_store.read(profile_dir).get("network") or {}
    try:
        return {**check_proxy_speed(network, direction), "last_checked": utc_now()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{profile_id}/action")
async def profile_action(profile_id: str, payload: dict = Body(...)):
    _profile_dir(profile_id)
    action = payload.get("action")
    if action not in ("start", "stop", "pause", "unpause"):
        raise HTTPException(status_code=400, detail="Invalid action")
    if action == "stop" and payload.get("force") is not True:
        from backend.services.automation_service import running_job
        job = running_job(profile_id)
        if job:
            # Stopping the browser mid-job fails the job with a confusing error, so ask first.
            raise HTTPException(status_code=409, detail={
                "code": "account_busy", "job": job,
                "error": f"This account is in the middle of {job}. Stopping it now ends the job and it fails."})
    try:
        return await run_profile_action(profile_id, action)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{profile_id}/paste")
async def profile_paste(profile_id: str, payload: dict = Body(...)):
    _profile_dir(profile_id)
    text = payload.get("text")
    if text is None:
        raise HTTPException(status_code=400, detail="Text is required")
    try:
        return await paste_text_to_container(profile_id, text, payload.get("mode", "both"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class ContainerFilePathRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


def _files_call(action):
    try:
        return action()
    except container_files.FileNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except container_files.ContainerFileError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{profile_id}/files")
def list_container_files(profile_id: str):
    """The PC browser's Downloads folder, where files sent from this computer go."""
    return _files_call(lambda: container_files.list_files(profile_id))


@router.post("/{profile_id}/files", status_code=201)
async def copy_container_file(profile_id: str, file: UploadFile = File(...)):
    """One file of any kind per request, so the app can show each file's own result."""
    import os
    import tempfile
    name = file.filename or "file"
    fd, temp = tempfile.mkstemp(prefix="browser-copy-")
    try:
        with os.fdopen(fd, "wb") as out:
            await run_in_threadpool(shutil.copyfileobj, file.file, out, 1024 * 1024)
        return await run_in_threadpool(lambda: _files_call(lambda: container_files.copy_file(profile_id, Path(temp), name)))
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


@router.post("/{profile_id}/files/from-path", status_code=201)
def copy_container_file_from_path(profile_id: str, request: ContainerFilePathRequest):
    """A file dropped from this computer, given by its path (this API is loopback-only)."""
    return _files_call(lambda: container_files.copy_local_file(profile_id, request.path))


@router.delete("/{profile_id}/files/{name:path}")
def remove_container_file(profile_id: str, name: str):
    return _files_call(lambda: container_files.remove_file(profile_id, name))


@router.delete("/{profile_id}")
def delete_profile(profile_id: str, deleteData: bool = Query(False)):
    profile_dir = _profile_dir(profile_id)
    try:
        from backend.modules.phone_manager.identities import keep_attention
        keep_attention(profile_id)
        release_proxy(profile_id)
        remove_container(profile_id)
        account_store.remove(profile_dir)
        if profile_dir.exists():
            if deleteData:
                shutil.rmtree(profile_dir, ignore_errors=True)
        return {"success": True}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{profile_id}/clean-evidence")
def clean_evidence_for_profile(profile_id: str, payload: dict = Body(...)):
    profile_dir = _profile_dir(profile_id)
    if not profile_dir.exists():
        raise HTTPException(status_code=404, detail="Profile not found")
    days = int(payload.get("days", 3))
    from backend.services.storage_housekeeping import cleaning, protected_execution_ids
    if cleaning():
        raise HTTPException(status_code=409, detail="Storage cleanup is running. Try again when it finishes.")
    metrics = clean_profile_evidence(profile_dir, days_threshold=days, protected=protected_execution_ids(load_posting_queue()))
    return {"success": True, "profile_id": profile_id, "days_kept": days, "metrics": metrics}
