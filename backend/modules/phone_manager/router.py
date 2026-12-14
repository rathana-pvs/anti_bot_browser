"""Phone Manager routes. Desktop-only: the module registry refuses them through the web gateway."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import hybrid_library, identities, jobs, library
from backend.services import android_devices

router = APIRouter(prefix="/api/phone-manager", tags=["phone-manager"])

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
        record = phone_reservations.clear_interrupted(android_devices.canonical_serial(serial))
    except phone_reservations.ReservationError as exc:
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
    phone = android_devices.canonical_serial(serial)
    record = android_devices.load_store()["devices"].get(phone)
    if record is None:
        raise HTTPException(status_code=404, detail="Device not found")
    try:
        recorded = hybrid_library.identities_for_phone({phone, *record.get("aliases", [])})
        library_available = True
    except hybrid_library.LibraryUnavailable:
        recorded, library_available = {}, False  # the users are still listed, without recorded identities
    # What Phone Manager itself saw on a user (a read, a backup, a restore) came from the phone and
    # is newer evidence than Hybrid's records; it counts only for the same user serial.
    scanned = (record.get("last_scan") or {}).get("users") or []
    serials = {user["user_id"]: user.get("user_serial") for user in scanned}
    for held in library.current_holders(phone):
        if held["user_serial"] is not None and serials.get(held["user_id"]) not in (None, held["user_serial"]):
            continue
        current = recorded.get(held["user_id"])
        if current is None or (current.get("recorded_at") or 0) <= held["at"]:
            recorded[held["user_id"]] = {"uid": held["uid"], "name": held["name"], "source": f"pm_{held['how']}",
                                         "status": "success", "recorded_at": held["at"], "binding_status": "observed"}

    def account(user_id: int, identity: dict | None) -> dict | None:
        link = jobs.linked_account(phone, user_id)
        if not link:
            return None
        uid = identities.account_uid(link["profile_id"])
        seen = identity and identity.get("binding_status") == "observed" and identity.get("uid")
        return {"profile_id": link["profile_id"], "name": link["name"], "facebook_uid": uid,
                "mismatch": bool(uid and seen and seen != uid)}

    users = []
    for user in scanned:
        identity = recorded.pop(user["user_id"], None)
        users.append({"user_id": user["user_id"], "name": user.get("name"), "user_serial": user.get("user_serial"),
                      "seen_in_last_scan": True, "identity": identity, "account": account(user["user_id"], identity)})
    users += [{"user_id": user_id, "name": None, "user_serial": None, "seen_in_last_scan": False,
               "identity": identity, "account": None} for user_id, identity in sorted(recorded.items())]
    return {"serial": phone, "scanned_at": (record.get("last_scan") or {}).get("scanned_at"),
            "library_available": library_available, "users": users}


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


class RestoreRequest(BaseModel):
    source: str
    backup_id: str
    replace_account: bool = False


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
                                              replace_account=request.replace_account))
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.post("/phones/{serial}/users/{user_id}/read")
def read_identity(serial: str, user_id: int) -> dict:
    """Starts reading which Facebook identity a user holds, from Facebook's own files."""
    try:
        return _public_job(jobs.start_read(serial, user_id))
    except jobs.AdmissionRefused as exc:
        raise _refusal(exc) from exc


@router.get("/identities")
def list_identities() -> list[dict]:
    """Facebook identities known to Phone Manager, with the accounts that are them. No credentials."""
    accounts: dict[str, list] = {}
    root = android_devices.PROFILES_DIR
    for folder in sorted(root.iterdir()) if root.exists() else []:
        uid = identities.account_uid(folder.name)
        if uid:
            config = identities._config(folder.name) or {}
            accounts.setdefault(uid, []).append({
                "profile_id": config.get("id") or folder.name, "name": config.get("name") or folder.name,
                "detached": bool(android_devices.detached_reason(config.get("runtime")))})
    return [{**row, "accounts": accounts.get(row["uid"], [])} for row in library.identities()]


@router.get("/identities/{uid}/credentials")
def identity_credentials(uid: str) -> dict:
    """One identity's saved password and 2FA secret, for the desktop's reveal action."""
    found = library.credentials(uid)
    if found is None:
        raise HTTPException(status_code=404, detail="Identity not found")
    return found


@router.get("/jobs")
def list_jobs(limit: int = 30) -> list[dict]:
    return [_public_job(job) for job in maintenance_jobs.jobs(max(1, min(limit, 200)))
            if job.get("module") == jobs.MODULE]


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = maintenance_jobs.get(job_id)
    if job is None or job.get("module") != jobs.MODULE:
        raise HTTPException(status_code=404, detail="Job not found")
    return _public_job(job)


@router.get("/backups")
def own_backups() -> list[dict]:
    """Backups captured by Phone Manager (Hybrid's library is listed separately)."""
    return library.listing()
