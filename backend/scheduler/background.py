import asyncio
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from backend.services.docker_service import (
    sample_cpu,
    sample_gpu,
    sample_container_stats,
    sample_profile_disk_usage,
)
from backend.services.automation_service import (
    heartbeat_scheduler_leases,
    dispatch_pending_queue,
    cleanup_orphaned_automation_containers,
)
from backend.services.adaptive_runtime import tick as adaptive_resource_tick
from backend.services.queue_network_recovery import check_network_recovery
from backend.services.auto_warming import tick as auto_warming_tick
from backend.services.storage_housekeeping import tick as storage_housekeeping_tick
from backend.services.central_server import report_tick as central_report_tick
from backend.services import proxy_usage

scheduler = AsyncIOScheduler()

def setup_background_tasks():
    # Initial samples
    sample_cpu()
    sample_gpu()
    sample_container_stats()
    sample_profile_disk_usage()

    # Periodic jobs
    scheduler.add_job(sample_cpu, "interval", seconds=2, id="sample_cpu", replace_existing=True)
    scheduler.add_job(sample_gpu, "interval", seconds=2, id="sample_gpu", replace_existing=True)
    scheduler.add_job(sample_container_stats, "interval", seconds=4, id="sample_container_stats", replace_existing=True)
    scheduler.add_job(adaptive_resource_tick, "interval", seconds=5, id="adaptive_resource_tick", replace_existing=True,
                      max_instances=1, coalesce=True)
    scheduler.add_job(sample_profile_disk_usage, "interval", seconds=10, id="sample_profile_disk_usage", replace_existing=True)
    scheduler.add_job(heartbeat_scheduler_leases, "interval", seconds=15, id="heartbeat_scheduler_leases", replace_existing=True)
    scheduler.add_job(dispatch_pending_queue, "interval", seconds=25, id="dispatch_pending_queue", replace_existing=True)
    scheduler.add_job(auto_warming_tick, "interval", seconds=60, id="auto_warming_tick", replace_existing=True,
                      max_instances=1, coalesce=True)
    scheduler.add_job(storage_housekeeping_tick, "interval", minutes=30, id="storage_housekeeping_tick", replace_existing=True,
                      max_instances=1, coalesce=True)
    scheduler.add_job(check_network_recovery, "interval", seconds=15, id="check_network_recovery", replace_existing=True, max_instances=1, coalesce=True)
    scheduler.add_job(cleanup_orphaned_automation_containers, "interval", seconds=15, id="cleanup_orphaned_automation_containers", replace_existing=True)
    # The first report goes 20 seconds after start, so the server never keeps an older app's report for 5 minutes.
    scheduler.add_job(central_report_tick, "interval", minutes=5, id="central_inventory_report", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=datetime.now() + timedelta(seconds=20))
    # Reads new Webshare activity for per-proxy usage; the first run waits for the app to settle.
    scheduler.add_job(proxy_usage.sync_tick, "interval", minutes=proxy_usage.SYNC_INTERVAL_MINUTES, id="proxy_usage_sync",
                      replace_existing=True, max_instances=1, coalesce=True, next_run_time=datetime.now() + timedelta(minutes=1))

    scheduler.start()
    asyncio.create_task(cleanup_orphaned_automation_containers())

def shutdown_background_tasks():
    if scheduler.running:
        scheduler.shutdown(wait=False)
