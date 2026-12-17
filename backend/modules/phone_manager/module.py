"""Phone Manager: phones, Android users, backups and maintenance (see the mini app plan).

Phase 1 provides only the shared phone reservations behind it; screens and operations follow.
"""
from backend.core.module_registry import DESKTOP_ONLY, Module, register
from backend.modules.phone_manager import identities
from backend.modules.phone_manager.router import router
from backend.services import android_devices

MODULE = register(Module(id="phone_manager", name="Phone Manager", router=router, access=DESKTOP_ONLY))
# Importing a phone user as an account checks the identity the phone last showed on it.
android_devices.use_identity_source(identities.identity_on_user)
