"""Phone Manager routes. Desktop-only: the module registry refuses them through the web gateway."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.core.resources import phone_reservations
from backend.modules.phone_manager import hybrid_library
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
    identities = _library(lambda: hybrid_library.identities_for_phone({phone, *record.get("aliases", [])}))
    scanned = (record.get("last_scan") or {}).get("users") or []
    users = [{"user_id": user["user_id"], "name": user.get("name"), "user_serial": user.get("user_serial"),
              "seen_in_last_scan": True, "identity": identities.pop(user["user_id"], None)} for user in scanned]
    users += [{"user_id": user_id, "name": None, "user_serial": None, "seen_in_last_scan": False,
               "identity": identity} for user_id, identity in sorted(identities.items())]
    return {"serial": phone, "scanned_at": (record.get("last_scan") or {}).get("scanned_at"), "users": users}
