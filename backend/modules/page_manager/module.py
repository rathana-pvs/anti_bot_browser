"""Page Manager: Facebook Pages, the identities that are their admins, and the accounts that work
as each Page (see docs/PAGE_MANAGEMENT_PLAN.md)."""
from backend.core.module_registry import DESKTOP_ONLY, Module, register
from backend.modules.page_manager.router import router

MODULE = register(Module(id="page_manager", name="Page Manager", router=router, access=DESKTOP_ONLY))

from backend.modules.page_manager import restore as _restore  # noqa: E402

_restore.watch_if_running()
