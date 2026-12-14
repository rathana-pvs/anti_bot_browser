"""Phone Manager routes. Desktop-only: the module registry refuses them through the web gateway."""
from fastapi import APIRouter, HTTPException

from backend.core.resources import phone_reservations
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
