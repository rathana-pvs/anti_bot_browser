"""This PC's link to the central server: connect with an enrollment code, check it, send its report, disconnect."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.services import central_server

router = APIRouter(prefix="/api/central", tags=["central"])


class ConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(min_length=1, max_length=300)
    code: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=100)


def _fail(exc: central_server.CentralError) -> HTTPException:
    # The server's 401/403 mean a bad code or token: a problem with the request, not with this app's API login.
    status = 400 if exc.status in (401, 403) else exc.status if 400 <= exc.status < 600 else 400
    return HTTPException(status_code=status, detail=str(exc))


@router.get("")
def central_status():
    return central_server.status()


@router.post("/connect")
def connect_central(request: ConnectRequest):
    try:
        return central_server.connect(request.url, request.code, request.name)
    except central_server.CentralError as exc:
        raise _fail(exc) from exc


@router.post("/disconnect")
def disconnect_central():
    central_server.disconnect()
    return central_server.status()


@router.post("/report")
def central_report():
    """Sends this PC's report (accounts on leased proxies, their phones, lease use) to the server now."""
    try:
        return central_server.report_inventory()
    except central_server.CentralError as exc:
        raise _fail(exc) from exc


@router.get("/cities")
def central_cities():
    """Cities where the central server has named proxies, with how many this user could take now."""
    try:
        return central_server.cities()
    except central_server.CentralError as exc:
        raise _fail(exc) from exc


@router.get("/names")
def central_names(city: str | None = None):
    """Names this user could take now (and the ones they hold), optionally in one city. Never an IP."""
    try:
        return central_server.names(city)
    except central_server.CentralError as exc:
        raise _fail(exc) from exc


@router.get("/gemini")
def central_gemini():
    """The server address and this PC's device token, to send Gemini calls through the server."""
    try:
        return central_server.gemini_token()
    except central_server.CentralError as exc:
        raise _fail(exc) from exc
