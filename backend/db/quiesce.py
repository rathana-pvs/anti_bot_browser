"""Refuse offline storage changes while a recorded local attempt can still write."""

from pathlib import Path

import psutil

from backend.db.account_import import read_source


def _runtime_runner(root):
    names = {"runner.py", "phone_manager_worker.py", "run_profile.sh"}
    for process in psutil.process_iter(["cmdline"]):
        try:
            args = process.info.get("cmdline") or ()
            if any(Path(arg).name in names for arg in args[1:4]) and Path(process.cwd()).resolve() == root:
                return True
        except (psutil.Error, OSError):
            continue
    return False


def require_quiescent(data_dir, database):
    from backend.core.resources.phone_reservations import process_alive

    reservations = list(read_source(data_dir / "phone_reservations.json", {}).get("reservations", []))
    jobs = list(read_source(data_dir / "maintenance_jobs.json", {}).get("jobs", []))
    owners = list(read_source(data_dir / "container_owners.json", {}).values())
    with database.read() as db:
        reservations.extend({"pid": row[0], "pid_started": row[1]} for row in db.execute(
            "SELECT process_pid,process_started FROM phone_reservations"
        ))
        owners.extend({"backend_pid": row[0], "backend_start_time": row[1]} for row in db.execute(
            "SELECT backend_pid,backend_start_time FROM container_owners"
        ))
        jobs.extend({"state": "running", "worker_pid": row[0], "worker_started": row[1]} for row in db.execute(
            "SELECT json_extract(intent,'$.worker_pid'),json_extract(intent,'$.worker_started') FROM operations "
            "WHERE state='external_running'"
        ))
    if (any(process_alive(row.get("pid"), row.get("pid_started")) for row in reservations)
            or any(process_alive(row.get("backend_pid"), row.get("backend_start_time")) for row in owners)
            or any(process_alive(job.get("worker_pid"), job.get("worker_started")) for job in jobs if job.get("state") == "running")
            or _runtime_runner(data_dir.parent.resolve())):
        raise RuntimeError("A recorded runner or maintenance process is still active")
