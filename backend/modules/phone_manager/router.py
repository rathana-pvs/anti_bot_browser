"""Phone Manager routes. Desktop-only: the module registry refuses them through the web gateway."""
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import flashing, hybrid_library, magisk_apk, identities, identity_import, jobs, leftovers, library, library_export, pixel_images, set_up_account
from backend.services import android_devices
from backend.services.adb_client import AdbError

router = APIRouter(prefix="/api/phone-manager", tags=["phone-manager"])


@router.get("/pixel-images")
def list_pixel_images() -> list[dict]:
    try:
        return pixel_images.listing()
    except pixel_images.ImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/pixel-images/magisk")
def saved_magisk_apk() -> dict | None:
    """The Magisk APK Root installs on a phone that has no Magisk app, or None."""
    return magisk_apk.public(magisk_apk.saved())


class PixelImageFolder(BaseModel):
    folder: str


@router.post("/pixel-images/import")
def import_pixel_images(body: PixelImageFolder) -> dict:
    """Imports every Magisk patch in a folder with its untouched original, reading each image's
    model and build from its own footer, and keeps the newest Magisk APK in it. Nothing on a phone
    changes."""
    try:
        return pixel_images.import_folder(Path(body.folder))
    except pixel_images.ImageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/phones/{serial}/pixel-images/{pair_id}/{action}")
def flash_pixel_image(serial: str, pair_id: str, action: str) -> dict:
    """Roots (writes the pair's Magisk patch) or unroots (writes its original) the phone, after
    checking its live model, build, slot and unlocked bootloader. Runs in the background."""
    if action not in (flashing.ROOT, flashing.UNROOT):
        raise HTTPException(status_code=404, detail="Unknown action")
    try:
        return flashing.start(serial, pair_id, action)
    except (flashing.FlashError, AdbError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/phones/{serial}/gallery-fix")
def gallery_fix(serial: str) -> dict:
    """Turns the phone's gallery markers off, so new files and screenshots work for every Android user on a
    phone with many of them. Roots only if it must, and unroots again. Runs in the background."""
    try:
        return flashing.start_gallery_fix(serial)
    except (flashing.FlashError, AdbError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/pixel-images/flash/{job_id}")
def pixel_flash_job(job_id: str) -> dict:
    job = flashing.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="That flash is no longer known")
    return job


@router.get("/pixel-images/bootloader")
def phones_in_bootloader() -> list[dict]:
    """Phones in the bootloader now, with the pair this app last flashed on each."""
    return flashing.bootloader_phones()


@router.post("/pixel-images/bootloader/{serial}/restore")
def restore_from_bootloader(serial: str) -> dict:
    """Writes back the original of the pair last flashed on a phone stuck in the bootloader."""
    try:
        return flashing.restore_from_bootloader(serial)
    except flashing.FlashError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/phones/{serial}/pixel-images/match")
def match_pixel_images(serial: str) -> dict:
    try:
        return pixel_images.match_device(serial)
    except (AdbError, pixel_images.ImageError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

_PUBLIC_FIELDS = ("phone", "holder", "profile_id", "attempt_id", "recovery", "state", "acquired_at", "interrupted_at")


def _public(record: dict) -> dict:
    return {key: record.get(key) for key in _PUBLIC_FIELDS}


@router.get("/reservations")
def list_reservations() -> list[dict]:
    """Which phones are held, by what, and whether an interrupted one is waiting for a check."""
    return [_public(record) for record in phone_reservations.reservations()]


@router.post("/reservations/{serial}/clear")
def clear_interrupted_reservation(serial: str) -> dict:
    """Frees a phone whose maintenance was interrupted, after someone has checked the phone."""
    try:
        serial = android_devices.canonical_serial(serial)
        reservation = phone_reservations.holder(serial)
        if reservation and reservation["state"] == phone_reservations.INTERRUPTED and reservation["holder"].startswith("proxy_move:"):
            from backend.services.android_ownership import review_proxy_move

            review_proxy_move(serial, reservation["holder"])
        record = phone_reservations.clear_interrupted(serial)
    except (phone_reservations.ReservationError, AdbError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _public(record)


# --- Hybrid backup library (read-only; credentials never leave Hybrid) -----------------------------

class HybridDataDirRequest(BaseModel):
    data_dir: str | None = None


def _library(read):
    try:
        return read()
    except hybrid_library.LibraryUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/library/status")
def library_status() -> dict:
    return hybrid_library.status()


@router.put("/library/location")
def set_library_location(request: HybridDataDirRequest) -> dict:
    """Where Hybrid keeps its data; empty goes back to the installed default."""
    return _library(lambda: hybrid_library.set_data_dir(request.data_dir))


@router.get("/library")
def library_listing() -> dict:
    return _library(hybrid_library.listing)


@router.get("/phones/{serial}/identities")
def phone_identities(serial: str) -> dict:
    """Each Android user on the phone, with the identity Hybrid last recorded for it. Users Hybrid
    knows of but the last scan did not find are listed too, marked as not seen."""
    from backend.modules.phone_manager import phone_users
    try:
        found = phone_users.listing(serial)
    except jobs.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    users = found["users"]
    # The Pages each user's identity (or its account's identity) is an admin of, from Page Manager.
    uids = {(user["identity"] or {}).get("uid") for user in users} | {(user["account"] or {}).get("facebook_uid") for user in users}
    admin_of = _pages_by_admin({uid for uid in uids if uid})
    for user in users:
        seen: dict[str, dict] = {}
        for uid in ((user["identity"] or {}).get("uid"), (user["account"] or {}).get("facebook_uid")):
            for page in admin_of.get(uid or "", []):
                seen.setdefault(page["page_id"], page)
        user["pages"] = list(seen.values())
    return found


def _pages_by_admin(uids: set[str]) -> dict[str, list[dict]]:
    """Page Manager's admins by UID; empty when its library can't be read (the users still list)."""
    try:
        from backend.modules.page_manager import library as page_library
        return page_library.pages_by_admin(uids)
    except Exception as error:  # noqa: BLE001 — Pages are extra information here
        print(f"[Phone Manager] Could not read Page admins: {error}")
        return {}


# --- maintenance: backup capture --------------------------------------------------------------------

_JOB_FIELDS = ("id", "operation", "title", "target", "state", "stage", "messages", "created_at", "started_at",
               "ended_at", "error", "result")


def _public_job(job: dict) -> dict:
    return {key: job.get(key) for key in _JOB_FIELDS}


@router.post("/phones/{serial}/users/{user_id}/backups")
def capture_backup(serial: str, user_id: int) -> dict:
    """Starts backing up one Android user's Facebook data. The phone is held until it finishes."""
    try:
        return _public_job(jobs.start_capture(serial, user_id))
    except jobs.PhoneBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except jobs.AdmissionRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class NewAccount(BaseModel):
    """The account a restore makes of the identity it writes. An empty name takes the Facebook name."""
    name: str = Field(default="", max_length=120)
    proxy: Literal["fresh", "keep", "none"] = "fresh"


class RestoreRequest(BaseModel):
    source: str
    backup_id: str
    user_serial: int
    replace_account: bool = False
    new_account: NewAccount | None = None


def _refusal(exc: jobs.AdmissionRefused) -> HTTPException:
    status = 409 if isinstance(exc, jobs.PhoneBusy) else 404 if isinstance(exc, jobs.NotFound) else 400
    return HTTPException(status_code=status, detail=str(exc))


@router.get("/phones/{serial}/users/{user_id}/restore-preview")
def restore_preview(serial: str, user_id: int, source: str, backup_id: str) -> dict:
    """What restoring this backup into this user would do, for the confirmation."""
    try:
        return jobs.restore_preview(serial, user_id, source, backup_id)
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.post("/phones/{serial}/users/{user_id}/restore")
def restore_backup(serial: str, user_id: int, request: RestoreRequest) -> dict:
    """Starts restoring a backup into one Android user. The user's current data is saved first."""
    try:
        return _public_job(jobs.start_restore(serial, user_id, request.source, request.backup_id,
                                              replace_account=request.replace_account,
                                              new_account=request.new_account and request.new_account.model_dump(),
                                              expected_user_serial=request.user_serial))
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.post("/phones/{serial}/users/{user_id}/set-up-account", status_code=201)
def set_up_account_for_user(serial: str, user_id: int) -> dict:
    """Creates the account of a user that already holds a Facebook login (after a restore or a
    read), from what the phone showed: no new sign-in. The caller starts its setup."""
    try:
        return set_up_account.set_up(serial, user_id)
    except android_devices.PhoneProxyUnavailable as exc:
        raise HTTPException(status_code=409, detail={"code": "phone_proxy_unavailable", "error": str(exc)}) from exc
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.post("/phones/{serial}/users/{user_id}/read")
def read_identity(serial: str, user_id: int) -> dict:
    """Starts reading which Facebook identity a user holds, from Facebook's own files."""
    try:
        return _public_job(jobs.start_read(serial, user_id))
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.post("/phones/{serial}/read-all")
def read_all_users(serial: str) -> dict:
    """Starts reading every Android user on the phone, one after another."""
    from backend.modules.phone_manager import read_all
    try:
        return read_all.start(serial)
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


class BackupAllRequest(BaseModel):
    only_missing: bool = True
    # The users to back up; omitted, every user that needs it.
    user_ids: list[int] | None = Field(default=None, max_length=100)


@router.get("/phones/{serial}/all-plan")
def all_users_plan(serial: str, operation: Literal["backup", "clean"], only_missing: bool = True) -> dict:
    """What Back up all or Clean all would do with each Android user, for the confirmation."""
    from backend.modules.phone_manager import phone_users
    try:
        return phone_users.plan(serial, operation, only_missing=only_missing)
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.post("/phones/{serial}/backup-all")
def backup_all_users(serial: str, request: BackupAllRequest) -> dict:
    """Starts backing up the chosen Android users (or every one that needs it), one after another."""
    from backend.modules.phone_manager import read_all
    try:
        return read_all.start_backup(serial, only_missing=request.only_missing, user_ids=request.user_ids)
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


class CleanAllRequest(BaseModel):
    user_ids: list[int] = Field(min_length=1, max_length=100)


@router.post("/phones/{serial}/clean-all")
def clean_all_users(serial: str, request: CleanAllRequest) -> dict:
    """Starts cleaning the confirmed Android users, one after another. Each is checked again just
    before it is wiped: only a user with nothing to lose (no login, or every identity backed up) is."""
    from backend.modules.phone_manager import read_all
    try:
        return read_all.start_clean(serial, request.user_ids)
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


class RestoreManyItem(BaseModel):
    backup_id: str
    user_id: int
    user_serial: int
    replace_account: bool = False
    new_account: NewAccount | None = None


class RestoreManyRequest(BaseModel):
    items: list[RestoreManyItem]


@router.post("/phones/{serial}/restore-many")
def restore_many_backups(serial: str, request: RestoreManyRequest) -> dict:
    """Starts restoring several Phone Manager backups into users of this phone, one after another."""
    from backend.modules.phone_manager import restore_many
    try:
        return restore_many.start(serial, [item.model_dump() for item in request.items])
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.get("/phones/{serial}/restore-many")
def restore_many_status(serial: str) -> dict:
    """How far restoring several backups on this phone has got; `running` false when none is in progress."""
    from backend.modules.phone_manager import restore_many
    return restore_many.status(serial) or {"running": False}


@router.get("/phones/{serial}/read-all")
def read_all_status(serial: str) -> dict:
    """How far reading, backing up or cleaning every user on the phone has got (`operation` says
    which); `running` false when none is in progress."""
    from backend.modules.phone_manager import read_all
    return read_all.status(serial) or {"running": False}


@router.get("/identities/leftovers")
def list_leftovers() -> list[dict]:
    """Phone users still logged in to Facebook with no account: what deleting an account left behind."""
    return leftovers.find()


@router.post("/identities/import", status_code=202)
async def import_identities(request: Request, collection: str | None = None, folder_id: str | None = None) -> dict:
    """Stream the selected export ZIP privately; a background job files its accounts (with their
    credentials) and Facebook backups. `collection` names the imported backups' group; `folder_id`
    files every imported account in that Library folder."""
    if folder_id is not None and not any(folder["id"] == folder_id for folder in library.folders()):
        raise HTTPException(status_code=404, detail="That folder no longer exists.")
    collection = " ".join((collection or "").split())[:200] or None
    try:
        length = int(request.headers["content-length"]) if "content-length" in request.headers else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid upload length.") from None
    if length is not None and not 0 < length <= identity_import.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Choose a ZIP no larger than 8 GiB.")
    if not identity_import.upload_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A ZIP import is already running.")

    upload = None
    handed_off = False
    try:
        folder = library._private_dir(library.LIBRARY_DIR)
        capacity = shutil.disk_usage(folder).free - identity_import.MIN_FREE_BYTES
        if capacity <= 0 or (length is not None and length > capacity):
            raise HTTPException(status_code=507, detail="Free more disk space before importing this ZIP.")
        # A temporary file has no retained path to clean up if the process dies.
        upload = tempfile.TemporaryFile(dir=folder)
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > identity_import.MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Choose a ZIP no larger than 8 GiB.")
            if received > capacity:
                raise HTTPException(status_code=507, detail="Free more disk space before importing this ZIP.")
            if chunk:
                await run_in_threadpool(upload.write, chunk)
        if received == 0 or (length is not None and received != length):
            raise HTTPException(status_code=400, detail="The ZIP upload was empty or incomplete.")
        job = identity_import.start(upload, jobs.MODULE, collection, folder_id)
        handed_off = True
    except ClientDisconnect:
        raise HTTPException(status_code=400, detail="The ZIP upload was interrupted.") from None
    except OSError:
        raise HTTPException(status_code=507, detail="The ZIP could not be staged on this computer.") from None
    except RuntimeError:
        raise HTTPException(status_code=503, detail="The ZIP import could not start.") from None
    else:
        return _public_job(job)
    finally:
        if not handed_off:
            try:
                if upload is not None:
                    upload.close()
            finally:
                identity_import.upload_lock.release()


class IdentityNotesRequest(BaseModel):
    notes: str = Field(max_length=library.MAX_NOTES)


@router.put("/identities/{uid}/notes")
def set_identity_notes(uid: str, request: IdentityNotesRequest) -> dict:
    """Keeps a note about a Facebook identity: shown on its backups and copied to every account that
    is it, and to the next account made for it."""
    if not identities.UID_RE.fullmatch(uid):
        raise HTTPException(status_code=400, detail="Not a Facebook UID.")
    notes = library.clean_notes(request.notes)
    accounts = android_devices.save_identity_notes(uid, notes)
    return {"uid": uid, "notes": notes, "accounts": accounts}


@router.get("/identities/{uid}/credentials")
def identity_credentials(uid: str) -> dict:
    """One identity's saved password and 2FA secret, for the desktop's reveal action."""
    found = library.credentials(uid)
    if found is None:
        raise HTTPException(status_code=404, detail="Identity not found")
    return found


@router.get("/jobs")
def list_jobs(limit: int = 30, operation: str | None = None) -> list[dict]:
    return [_public_job(job) for job in maintenance_jobs.jobs(max(1, min(limit, 200)), module=jobs.MODULE,
                                                              operation=operation)]


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = maintenance_jobs.get(job_id)
    if job is None or job.get("module") != jobs.MODULE:
        raise HTTPException(status_code=404, detail="Job not found")
    return _public_job(job)


@router.get("/backups")
def own_backups() -> list[dict]:
    """Backups captured or imported by Phone Manager (Hybrid's library is listed separately). Each
    says who uses its identity now (`in_use`): the active account that is it, or else the phone
    user last seen holding it; null when neither. `pages` are the Pages its identity is an admin of
    in Page Manager: such an identity is not free to restore as a new one either."""
    use = _identity_use()
    backups = library.listing()
    admin_of = _pages_by_admin({backup["identity_uid"] for backup in backups if backup["identity_uid"]})
    return [{**backup, "in_use": use.get(backup["identity_uid"] or ""), "pages": admin_of.get(backup["identity_uid"] or "", [])}
            for backup in backups]


def _identity_use() -> dict[str, dict]:
    """Per UID: {account: {profile_id, name}|None, where: "PC" | "<phone> · <user>"|None, surface: pc|phone,
    and on a phone `phone` (its serial) and `user_id`, so the Library can back that user up}."""
    devices = android_devices.load_store().get("devices", {})

    def phone_user(serial: str | None, user_id, user_name) -> str:
        serial = android_devices.canonical_serial(serial or "")
        label = (devices.get(serial) or {}).get("label") or serial
        return f"{label} · {user_name or f'user {user_id}'}"

    use: dict[str, dict] = {}
    root = android_devices.PROFILES_DIR
    for folder in sorted(root.iterdir()) if root.exists() else []:
        uid = identities.account_uid(folder.name)
        config = identities._config(folder.name) if uid else None
        if not config or android_devices.detached_reason(config.get("runtime")):
            continue
        runtime = config.get("runtime") or {}
        where = (phone_user(runtime.get("device_serial"), runtime.get("android_user_id"), runtime.get("android_user_name"))
                 if runtime.get("kind") == android_devices.ANDROID_RUNTIME else "PC")
        phone = runtime.get("kind") == android_devices.ANDROID_RUNTIME
        use.setdefault(uid, {"account": {"profile_id": config.get("id") or folder.name,
                                         "name": config.get("name") or folder.name}, "where": where,
                             "surface": "phone" if phone else "pc",
                             **({"phone": android_devices.canonical_serial(runtime.get("device_serial") or ""),
                                 "user_id": runtime.get("android_user_id")} if phone else {})})
    for held in library.current_holders():
        if held.get("uid") and held["uid"] not in use:
            use[held["uid"]] = {"account": None, "where": phone_user(held.get("phone"), held.get("user_id"), held.get("user_name")),
                                "surface": "phone", "phone": android_devices.canonical_serial(held.get("phone") or ""),
                                "user_id": held.get("user_id")}
    return use


# How many backups or accounts one delete may take.
MAX_BACKUPS_AT_ONCE = 2000


# Library ZIP export runs, newest last; in memory, since an export only writes a file and can simply be run again.
_exports: dict[str, dict] = {}
_exports_lock = threading.Lock()
_KEEP_EXPORTS = 20


class ExportIdentitiesRequest(BaseModel):
    uids: list[str] = Field(min_length=1, max_length=library_export.MAX_ACCOUNTS)
    # Omitted for text: the file comes back to the page to save instead.
    folder: str | None = Field(default=None, min_length=1, max_length=4096)
    columns: list[str] = Field(default=list(library_export.DEFAULT_COLUMNS), max_length=len(library_export.TEXT_COLUMNS))
    header: bool = False


def _export_rows(uids: list[str]) -> tuple[list[dict], dict[str, str]]:
    """The Library rows to export, in the order asked, and folder names by id."""
    listing = identity_library()
    by_uid = {row["uid"]: row for row in listing["identities"]}
    rows = [by_uid[uid] for uid in dict.fromkeys(uids) if uid in by_uid]
    if not rows:
        raise HTTPException(status_code=404, detail="None of these accounts are in the Library.")
    return rows, {folder["id"]: folder["name"] for folder in listing["folders"]}


def _export_folder(value: str) -> Path:
    folder = Path(value)
    try:
        library.check_export_folder(folder)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return folder


@router.get("/identities/export/columns")
def export_columns() -> dict:
    return {"columns": [{"id": key, "label": label} for key, label in library_export.TEXT_COLUMNS.items()],
            "default": list(library_export.DEFAULT_COLUMNS)}


@router.post("/identities/export/text")
def export_identities_text(request: ExportIdentitiesRequest) -> dict:
    """Exports accounts as one `|`-separated line each, with the columns asked, in their order. Into
    the folder given, or returned as `content` for the page to save. It holds passwords and 2FA
    secrets in plain text."""
    rows, folder_names = _export_rows(request.uids)
    try:
        lines, replaced = library_export.text_lines(rows, request.columns, header=request.header, folder_names=folder_names)
    except library_export.ExportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    accounts = len(rows)
    if request.folder is None:
        return {"content": "\n".join(lines) + "\n", "filename": f"accounts-{library_export._stamp()}.txt",
                "accounts": accounts, "replaced": replaced}
    folder = _export_folder(request.folder)
    try:
        path = library_export.write_text(folder, lines)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"The file could not be written there: {exc.strerror or exc}") from exc
    return {"path": str(path), "accounts": accounts, "replaced": replaced}


def _run_zip_export(export_id: str, rows: list[dict], payload: bytes, folder: Path) -> None:
    def progress(state: dict) -> None:
        with _exports_lock:
            _exports[export_id].update(state)
    try:
        result = library_export.write_zip(folder, rows, payload, progress)
        change = {"state": "done", **result}
    except (OSError, ValueError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        change = {"state": "failed", "error": f"The ZIP could not be written there: {reason}"[:300]}
    with _exports_lock:
        _exports[export_id].update(change, current=None)


@router.post("/identities/export/zip")
def export_identities_zip(request: ExportIdentitiesRequest) -> dict:
    """Starts writing accounts and their Latest backups as a ZIP in the import format into the folder
    given; follow it with GET /backups/export/{id}."""
    if request.folder is None:
        raise HTTPException(status_code=400, detail="Choose a folder to save the ZIP in.")
    folder = _export_folder(request.folder)
    rows, folder_names = _export_rows(request.uids)
    try:
        payload, _backups = library_export.check_zip(rows, folder_names)
    except library_export.ExportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    export_id = uuid.uuid4().hex
    with _exports_lock:
        _exports[export_id] = {"id": export_id, "kind": "zip", "state": "running", "folder": str(folder), "done": 0,
                               "total": 0, "current": None, "bytes_done": 0, "bytes_total": 0, "accounts": len(rows),
                               "path": None, "exported": [], "missing": [], "error": None}
        for old in list(_exports)[:-_KEEP_EXPORTS]:
            if _exports[old]["state"] != "running":
                del _exports[old]
        started = dict(_exports[export_id])
    threading.Thread(target=_run_zip_export, args=(export_id, rows, payload, folder),
                     name=f"pm-zip-export-{export_id[:8]}", daemon=True).start()
    return started


@router.get("/backups/export/{export_id}")
def export_status(export_id: str) -> dict:
    with _exports_lock:
        found = _exports.get(export_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Export not found")
        return dict(found)


class BackupFolderRequest(BaseModel):
    name: str = Field(max_length=200)


# Once added to a held account's attention reason, and so kept with identities removed while held.
STALE_HOLD_SENTENCE = " The account is on hold: nothing automatic runs until you release it."


@router.get("/identities/library")
def identity_library() -> dict:
    """The Library: one row per Facebook identity, and the Unidentified backups.

    `location` is `on_device` when an account (PC or phone) is it, a phone user was last seen
    holding it, or it admins a Page in Page Manager; otherwise `unused`. `attention` holds the
    person's own flag (`manual`), the active account's health attention from warming, queued posting
    or Check now (`system`), and for an identity with no account the reason its last account had
    (`last`). `flagged` is whether any of them is set. `backup` is the Latest backup, the only one
    shown; `can_use_original` offers Use original when it is broken."""
    rows = library.library_rows()
    use = _identity_use()
    admin_of = _pages_by_admin({row["uid"] for row in rows["identities"]})
    remembered = {row["uid"]: row["attention_last_at"] or 0 for row in rows["identities"] if row["attention_last"]}
    system, passed, detached = identities.account_attention(remembered)
    if passed:
        library.clear_remembered_attention(passed)
    result = []
    for row in rows["identities"]:
        uid = row["uid"]
        in_use, pages = use.get(uid), admin_of.get(uid, [])
        manual = {"at": row["attention_at"], "note": row["attention_note"]} if row["attention_at"] else None
        last = None
        if row["attention_last"] and row["attention_last"].endswith(STALE_HOLD_SENTENCE):
            # Kept for a while after a held account was removed; the hold went with the account.
            row = {**row, "attention_last": row["attention_last"][:-len(STALE_HOLD_SENTENCE)].rstrip()}
            library.remember_attention(uid, row["attention_last"], row["attention_last_at"])
        if not in_use or not (in_use.get("account")):
            if row["attention_last"] and uid not in passed:
                last = {"reason": row["attention_last"], "at": row["attention_last_at"]}
            elif uid in detached:
                last = {"reason": detached[uid]["reason"], "at": None}
        attention = {"manual": manual, "system": system.get(uid), "last": last}
        result.append({**{key: value for key, value in row.items()
                          if key not in ("attention_at", "attention_note", "attention_last", "attention_last_at")},
                       "location": "on_device" if in_use or pages else "unused", "in_use": in_use, "pages": pages,
                       "attention": attention, "flagged": any(attention.values())})
    return {"identities": result, "unidentified": rows["unidentified"], "folders": library.folders(),
            "hidden_copies": library.hidden_copies()}


@router.post("/library/hidden-copies/delete")
def delete_hidden_copies() -> dict:
    """Frees disk space by deleting the older backups the Library keeps out of sight. Originals,
    Latest backups, Unidentified backups and Hybrid's library are never touched; a copy a running
    restore uses is skipped."""
    return library.delete_hidden_copies(_backups_restoring())


class AttentionRequest(BaseModel):
    on: bool
    note: str | None = Field(default=None, max_length=library.ATTENTION_NOTE_MAX * 2)


@router.put("/identities/{uid}/attention")
def set_identity_attention(uid: str, request: AttentionRequest) -> dict:
    """The person's own attention flag on an identity; only they clear it."""
    if not identities.UID_RE.fullmatch(uid):
        raise HTTPException(status_code=400, detail="Not a Facebook UID.")
    if not library.set_attention(uid, request.on, request.note):
        raise HTTPException(status_code=404, detail="That Facebook identity is not in the library.")
    return {"uid": uid, "on": request.on}


class MoveIdentitiesRequest(BaseModel):
    uids: list[str] = Field(max_length=5000)
    folder_id: str | None = None


@router.post("/identities/move")
def move_identities(request: MoveIdentitiesRequest) -> dict:
    """Files identities into a folder, or into none (Other)."""
    try:
        return {"moved": library.move_identities(request.uids, request.folder_id)}
    except library.FolderError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class DeleteIdentitiesRequest(BaseModel):
    uids: list[str]


@router.post("/identities/delete")
def delete_identities(request: DeleteIdentitiesRequest) -> dict:
    """Deletes Unused identities for good: the saved login and every backup of each. Refused, all or
    none, when one is on a device (an account, a phone user, or a Page admin) or a running restore
    uses one of its backups."""
    if not request.uids or len(request.uids) > MAX_BACKUPS_AT_ONCE:
        raise HTTPException(status_code=400, detail=f"Choose between 1 and {MAX_BACKUPS_AT_ONCE} identities to delete.")
    use = _identity_use()
    admin_of = _pages_by_admin(set(request.uids))
    on_device = [uid for uid in request.uids if use.get(uid) or admin_of.get(uid)]
    if on_device:
        raise HTTPException(status_code=409, detail=f"{len(on_device)} of these identities are on a device or admin a Page; "
                                                    "only Unused identities can be deleted.")
    try:
        return library.delete_identities(request.uids, _backups_restoring())
    except library.BackupInUse as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _backups_restoring() -> set[str]:
    return {job["target"].get("backup_id") for job in maintenance_jobs.running()
            if job.get("module") == jobs.MODULE and job.get("operation") == jobs.RESTORE
            and job.get("target", {}).get("source") == "phone_manager"}


@router.post("/identities/{uid}/use-original")
def use_original_backup(uid: str) -> dict:
    """Its Latest backup is broken: make the Original the one in use. Nothing on a phone changes."""
    try:
        return {"uid": uid, **library.use_original(uid)}
    except library.SlotError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/library/summary")
def library_summary() -> dict:
    """How the backups are sorted per identity (Original, Latest, hidden copies, Unidentified), and
    the identities whose backups sat in more than one folder before the move to the Library."""
    return library.slot_summary()


@router.post("/backup-folders")
def create_backup_folder(request: BackupFolderRequest) -> dict:
    try:
        return library.create_folder(request.name)
    except library.FolderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/backup-folders/{folder_id}")
def rename_backup_folder(folder_id: str, request: BackupFolderRequest) -> dict:
    try:
        library.rename_folder(folder_id, request.name)
    except library.FolderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@router.delete("/backup-folders/{folder_id}")
def delete_backup_folder(folder_id: str) -> dict:
    """Removes a folder. Its accounts (and any backups filed in it) are kept, in no folder."""
    try:
        return {"unfiled": library.delete_folder(folder_id)}
    except library.FolderError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class DeleteBackupsRequest(BaseModel):
    ids: list[str]


@router.post("/backups/delete")
def delete_backups(request: DeleteBackupsRequest) -> dict:
    """Deletes Phone Manager backups (captured, before-restore or imported), all or none. A backup a
    running restore still uses is refused. Hybrid's library is never touched."""
    if not request.ids or len(request.ids) > MAX_BACKUPS_AT_ONCE:
        raise HTTPException(status_code=400, detail=f"Choose between 1 and {MAX_BACKUPS_AT_ONCE} backups to delete.")
    in_use = {job["target"].get("backup_id") for job in maintenance_jobs.running()
              if job.get("module") == jobs.MODULE and job.get("operation") == jobs.RESTORE
              and job.get("target", {}).get("source") == "phone_manager"}
    try:
        return library.delete_backups(request.ids, in_use)
    except library.BackupInUse as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
