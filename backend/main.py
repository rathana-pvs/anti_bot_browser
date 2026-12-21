import os
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from backend.security import DesktopSessionAuthMiddleware
from backend.runtime_service import exclusive_backend, publish_session
from backend.db import settings as settings_store
from backend.modules.page_manager import restore as page_restore
from backend.routers import events as database_events
from backend.worker import service as worker_service
from backend.idempotency import IdempotencyMiddleware
from backend.observability import RequestLoggingMiddleware, configure_structured_logging

from backend.config import SHARED_MEDIA_DIR, MANAGER_DIST_DIR
from backend.scheduler.background import setup_background_tasks, shutdown_background_tasks
from backend.services.automation_service import (
    recover_stale_queue_executions,
    active_automation_tasks,
    cleanup_orphaned_automation_containers,
)
from backend.services import container_lifecycle
from backend.services.queue_service import load_posting_queue, save_posting_queue
from backend.services.ocr_worker_service import start_shared_ocr_worker, stop_shared_ocr_worker

from backend.routers import (
    settings,
    central,
    profiles,
    devices,
    evidence,
    proxies,
    brains,
    automation,
    queue,
    media,
    ai,
    support,
    system,
    worker,
    live,
    reel_creator,
    storage,
    websites,
    page_info as page_info_router,
    email_update as email_update_router,
    web_access as web_access_router,
)

configure_structured_logging()
logger = logging.getLogger("automat.lifecycle")

@asynccontextmanager
async def lifespan(app: FastAPI):
    debug_watchdog = None
    if os.environ.get('MANAGER_DEBUG_LOOP_WATCHDOG') == '1':
        import faulthandler
        async def trace_blocked_loop():
            while True:
                faulthandler.dump_traceback_later(10, repeat=True)
                await asyncio.sleep(1)
        debug_watchdog = asyncio.create_task(trace_blocked_loop())
    from backend import loop_profiler
    from backend.config import DATA_DIR
    loop_profiler.start(DATA_DIR / 'debug_loop_profile', DATA_DIR / 'loop_profile.txt')
    with (exclusive_backend() as data_dir, settings_store.activate(data_dir) as database,
          database_events.attach(app, database)):
        session_path = None
        try:
            # Startup
            from backend.config import configure_ocr_runtime
            from backend.services.resource_service import settings_manager
            settings_manager.reload()
            configure_ocr_runtime(settings_manager.ocr_engine)
            # Add the bundled Live family to the existing Brain manager without
            # overwriting user-installed workflow versions or its catalog.
            from automation.engine.live_brain import install_bundled_live_brain
            from backend.config import AUTOMATION_RUNNER, ROOT_DIR
            install_bundled_live_brain(AUTOMATION_RUNNER.parent, ROOT_DIR / 'automation')
            recover_stale_queue_executions("manager_startup_stale_lease")
            # Before any job is admitted: keep phones whose runner survived the last run, release the
            # rest, and keep interrupted maintenance until someone checks the phone.
            from backend.core.resources import phone_reservations
            from backend.services import android_devices  # noqa: F401 (sets the phone identity resolver)
            from backend.services.android_ownership import reconcile_proxy_moves
            reconcile_proxy_moves()
            held = phone_reservations.reconcile()
            if held:
                logger.warning("phone_reservations_kept", extra={"event": "phone_reservations_kept",
                               "phones": [f"{item['phone']}={item['holder']}:{item['state']}" for item in held]})
            # Maintenance from the last run: wait on workers still running, settle the rest from their
            # results. An interrupted one keeps its phone held; nothing is restarted.
            from backend.modules.phone_manager import jobs as phone_manager_jobs
            still_running = phone_manager_jobs.reconcile()
            if still_running:
                logger.warning("maintenance_workers_survived", extra={"event": "maintenance_workers_survived",
                               "jobs": still_running})
            page_restore.watch_if_running()
            container_lifecycle.SHUTTING_DOWN = False
            legacy_queue = load_posting_queue()
            container_lifecycle.import_legacy_owners(legacy_queue)
            save_posting_queue(legacy_queue)
            await cleanup_orphaned_automation_containers()
            shared_ocr = start_shared_ocr_worker()
            setup_background_tasks()
            logger.info(
                "backend_started",
                extra={"event": "backend_started", "stage": "ready" if shared_ocr.get("url") else "ocr_local_fallback"},
            )
            await worker_service.start()
            reel_creator.get_service().start()
            session_path = publish_session()
            from backend.services.web_access import backend_port_from_launch, web_access
            web_access.resume(backend_port_from_launch())
            yield
        finally:
            await asyncio.to_thread(page_restore.stop_watching)
            if debug_watchdog is not None:
                debug_watchdog.cancel()
                faulthandler.cancel_dump_traceback_later()
            from backend.services.web_access import web_access
            await web_access.shutdown()
            await asyncio.to_thread(reel_creator.get_service().stop)
            await worker_service.stop()
            # Shutdown
            container_lifecycle.SHUTTING_DOWN = True
            shutdown_background_tasks()
            await cleanup_orphaned_automation_containers(force=True)
            stop_shared_ocr_worker()
            logger.info("backend_stopped", extra={"event": "backend_stopped"})
            if session_path:
                session_path.unlink(missing_ok=True)

app = FastAPI(
    title="Isolated Browser Manager",
    description="Anti-Bot Browser Automation & Multi-Profile Manager API",
    version="1.0.0",
    lifespan=lifespan,
)
app.include_router(database_events.router)

app.add_middleware(DesktopSessionAuthMiddleware)
app.add_middleware(IdempotencyMiddleware)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
        "http://localhost:5173",
        "http://127.0.0.1:1420",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    # If-None-Match/ETag let an unchanged queue poll come back as an empty 304.
    allow_headers=["Content-Type", "X-Manager-Token", "If-None-Match"],
    expose_headers=["X-Reel-Warnings", "ETag"],
)

# Register API Routers
app.include_router(settings.router)
app.include_router(profiles.router)
app.include_router(devices.router)
app.include_router(evidence.router)
app.include_router(proxies.router)
app.include_router(central.router)
app.include_router(brains.router)
app.include_router(automation.router)
app.include_router(queue.router)
app.include_router(media.router)
app.include_router(ai.router)
app.include_router(support.router)
app.include_router(system.router)
app.include_router(worker.router)
app.include_router(live.router)
app.include_router(reel_creator.router)
app.include_router(storage.router)
app.include_router(websites.router)
app.include_router(page_info_router.router)
app.include_router(email_update_router.router)
app.include_router(web_access_router.router)

# Mini app modules: each module's routes are guarded by its declared access level.
from backend.core import module_registry
from backend.modules.phone_manager import module as _phone_manager_module  # noqa: F401 (registers it)
from backend.modules.page_manager import module as _page_manager_module  # noqa: F401 (registers it)
app.include_router(module_registry.router)
module_registry.include_modules(app)

# Mount /shared_media static directory
if not SHARED_MEDIA_DIR.exists():
    SHARED_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/shared_media", StaticFiles(directory=str(SHARED_MEDIA_DIR)), name="shared_media")

# SPA fallback if dist directory exists
if MANAGER_DIST_DIR.exists():
    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        target = MANAGER_DIST_DIR / full_path
        if target.exists() and target.is_file():
            return FileResponse(target)
        index_file = MANAGER_DIST_DIR / "index.html"
        if index_file.exists():
            return FileResponse(index_file)
        return {"error": "Dashboard not built"}

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", "3001"))
    uvicorn.run(app, host="127.0.0.1", port=port, reload=False)
