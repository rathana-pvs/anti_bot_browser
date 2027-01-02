"""Page Manager: Facebook Pages, the identities that are their admins, and the accounts that work
as each Page (see docs/PAGE_MANAGEMENT_PLAN.md).

Reachable from other devices through the web gateway, like Phone Manager. Export writes into a
folder on this PC from the desktop app, and returns the file to download in a browser."""
from backend.core.module_registry import REMOTE_ALLOWED, Module, register
from backend.modules.page_manager.router import router

MODULE = register(Module(id="page_manager", name="Page Manager", router=router, access=REMOTE_ALLOWED))
