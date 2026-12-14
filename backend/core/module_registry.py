"""Mini app modules: what ships with the app, and who may reach each module's routes.

A module declares a stable ID, a display name, its API router and an access level. Routes are
desktop-only unless the module says otherwise: the LAN web gateway forwards every `/api/` request
to this backend, so a module's routes would otherwise be reachable from other devices. Requests
that come through the gateway carry a header the gateway sets itself (and strips from clients),
and desktop-only routes refuse them.

The router dependency covers HTTP routes. A module's WebSocket routes must check the gateway
header themselves.

Modules ship with the application; nothing is loaded or installed at run time.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request

from backend.services.web_gateway import GATEWAY_HEADER

DESKTOP_ONLY = "desktop"
REMOTE_ALLOWED = "remote"


@dataclass(frozen=True)
class Module:
    id: str
    name: str
    router: APIRouter
    access: str = DESKTOP_ONLY
    # Returns why the module can't be used on this PC (a missing tool, say), or None when it can.
    unavailable: Callable[[], str | None] | None = None


_modules: dict[str, Module] = {}


def from_web_gateway(request: Request) -> bool:
    return request.headers.get(GATEWAY_HEADER) == "1"


def require_desktop(request: Request) -> None:
    if from_web_gateway(request):
        raise HTTPException(status_code=403, detail="This is only available on the PC running the app.")


def register(module: Module) -> Module:
    if module.access not in (DESKTOP_ONLY, REMOTE_ALLOWED):
        raise ValueError(f"Unknown access level for module {module.id}: {module.access}")
    if module.id in _modules:
        raise ValueError(f"Module {module.id} is already registered")
    _modules[module.id] = module
    return module


def modules() -> list[Module]:
    return list(_modules.values())


def include_modules(app: FastAPI) -> None:
    """Adds every registered module's routes, guarded by its access level."""
    for module in _modules.values():
        dependencies = [Depends(require_desktop)] if module.access == DESKTOP_ONLY else []
        app.include_router(module.router, dependencies=dependencies)


router = APIRouter(prefix="/api/modules", tags=["modules"])


@router.get("")
def list_modules(request: Request) -> list[dict]:
    """The modules this app has, and whether each can be used from where the request came from."""
    remote = from_web_gateway(request)
    result = []
    for module in _modules.values():
        reason = module.unavailable() if module.unavailable else None
        if reason is None and remote and module.access == DESKTOP_ONLY:
            reason = "Only available on the PC running the app."
        result.append({"id": module.id, "name": module.name, "access": module.access,
                       "available": reason is None, "reason": reason})
    return result
