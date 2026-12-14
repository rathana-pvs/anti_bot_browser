"""Phone Manager: phones, Android users, backups and maintenance (see the mini app plan).

Phase 1 provides only the shared phone reservations behind it; screens and operations follow.
"""
from backend.core.module_registry import DESKTOP_ONLY, Module, register
from backend.modules.phone_manager.router import router

MODULE = register(Module(id="phone_manager", name="Phone Manager", router=router, access=DESKTOP_ONLY))
