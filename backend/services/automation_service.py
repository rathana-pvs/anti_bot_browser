from automation.warming_options import normalize_warming_options
from automation.preparation_result import read_result as read_preparation_result
import asyncio
import json
import os
import re
import subprocess
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

from backend.worker.service import cloud_execution_allowed

from backend.run_context import runner_input
from backend.config import (
    ROOT_DIR,
    PROFILES_DIR,
    BRAINS_DIR,
    BRAIN_CLI,
    AUTOMATION_PYTHON,
    AUTOMATION_RUNNER,
    MANAGER_INSTANCE_ID,
)
from backend.services.docker_service import (
    get_container_status,
    get_container_statuses,
    count_running_profile_containers,
    claim_container_start_admission,
    automation_worker_env,
    record_effective_profile_environment,
    run_profile_launcher,
    get_scheduler_config,
    CONTAINER_START_SPACING_MS,
)
from backend.services.publication_evidence import PUBLICATION_STAGES
from backend.services.queue_scheduler import (
    is_lease_active,
    scheduler_snapshot,
    can_acquire_scheduler_slot,
    claim_execution_lease,
    preparation_has_room,
    refresh_execution_lease,
    release_execution_lease,
    worker_silence_timeout_ms,
    find_stale_running_executions,
)
from backend.services.queue_safety import (
    apply_comment_retry_result,
    apply_warming_result,
    can_retry_first_comment,
    has_publication_evidence,
    is_preparation_attempt,
    repair_interrupted_warming,
    repair_identity_verification_skip,
    repair_phone_checkpoint_skip,
)
from backend.services.profile_pipeline import (
    ordered_due_executions,
    count_buffered_preparations,
    batch_iteration_availability,
)
from backend.services.queue_service import (
    load_posting_queue,
    load_recent_queue,
    load_queue_for,
    save_posting_queue,
    find_queue_execution,
    with_queue_claim_lock,
    persist_queue_execution_stage,
    persist_queue_execution_evidence,
    heartbeat_queue_execution,
    queue_uses_database,
    apply_interrupted_execution_recovery,
    complete_queue_preparation,
    execution_logs,
    _QUEUE_IO_LOCK,
)

from backend.services import container_lifecycle as lifecycle
from backend.services import network_recovery
from backend.services.publication_recovery import apply_published_result, recover_completed_publication
from backend.services.android_devices import ensure_not_android
from backend.services import android_devices, android_jobs, phone_offline_skip

# Brain CLI wrapper
def run_brain_cli(args: list[str]) -> dict:
    try:
        cmd = [str(AUTOMATION_PYTHON), str(BRAIN_CLI), "--root", str(BRAINS_DIR), *args]
        out = subprocess.check_output(cmd, cwd=str(ROOT_DIR), text=True, stderr=subprocess.PIPE, timeout=10).strip()
        return json.loads(out or "{}")
    except subprocess.CalledProcessError as err:
        stdout = (err.stdout or "").strip()
        if stdout:
            try:
                parsed = json.loads(stdout)
                if parsed.get("error"):
                    raise RuntimeError(parsed["error"])
            except json.JSONDecodeError:
                pass
        stderr = (err.stderr or "").strip()
        raise RuntimeError(stderr or str(err))

def resolve_brain_pin(brain_id: str, requested_version: str | None = None) -> dict:
    listing = run_brain_cli(["list"])
    family = next((b for b in listing.get("brains", []) if b.get("id") == brain_id), None)
    if not family:
        raise RuntimeError(f"Brain {brain_id} is not installed")
    directory = requested_version or family.get("active_version") or "bundled_default"
    version = next((v for v in family.get("versions", []) if v.get("directory") == directory), None)
    if not version or version.get("status") != "valid":
        raise RuntimeError(f"Brain {brain_id} version {directory} is not valid")
    return {
        "id": brain_id,
        "directory": directory,
        "version": version.get("version"),
        "digest": version.get("digest"),
        "brain_api_version": version.get("brain_api_version"),
    }

async def _iter_process_lines(stream):
    """Read runner JSON/log lines without StreamReader.readline's 64 KiB cap.

    Chunked reads keep draining the pipe even when a final telemetry result is
    larger than asyncio's stream buffer. Preserve full lines for JSON parsing.
    """
    pending = bytearray()
    while chunk := await stream.read(64 * 1024):
        pending.extend(chunk)
        start = 0
        while (end := pending.find(b"\n", start)) != -1:
            yield bytes(pending[start:end + 1])
            start = end + 1
        if start:
            del pending[:start]
    if pending:
        yield bytes(pending)


# In-memory tasks registry
active_automation_tasks: dict[str, dict] = {}
_queue_execution_tasks: dict[str, asyncio.Task] = {}


def is_warming_in_progress(execution: dict, post_type: str | None) -> bool:
    """A local job warming its account: a warm-up item, or a post warming up before it posts.
    Stopping either can't leave a post half-published."""
    if execution.get("cloud_attempt_id"):
        return False
    status = execution.get("status")
    return status == "preparing" or (status == "running" and post_type == "warming")


async def stop_warming_execution(execution_id: str) -> dict:
    """Stop one job's warm-up and cancel the job; other work keeps going."""
    result = await cancel_all_local_posts(execution_id=execution_id, warming_only=True)
    return {**result, "message": "Stopped the warm-up and cancelled this job."}


async def cancel_all_local_posts(batch_id: str | None = None, execution_id: str | None = None,
                                 warming_only: bool = False) -> dict:
    """Cancel local work, ending active Live broadcasts through their stop flow.
    `execution_id` narrows it to that one job; `warming_only` refuses unless it is warming up."""
    live_execution_ids = set()
    def cancel_schedule():
        queue = load_posting_queue()
        batches = queue.get("daily_batches", [])
        if batch_id is not None:
            batches = [batch for batch in batches if batch.get("batch_id") == batch_id]
            if not batches:
                raise KeyError("Batch not found")
        selected = []
        found = []
        for batch in batches:
            for post in batch.get("posts", []):
                for execution in post.get("executions", []):
                    if execution_id is not None:
                        if execution.get("execution_id") != execution_id:
                            continue
                        found.append(execution)
                        # Checked under the claim lock so a job that just moved on to posting isn't stopped.
                        if warming_only and not is_warming_in_progress(execution, post.get("type")):
                            raise RuntimeError("This job isn't warming up right now.")
                    if post.get("type") == "live":
                        live_execution_ids.add(execution["execution_id"])
                    if (not execution.get("cloud_attempt_id")
                            and (execution.get("network_recovery") or {}).get("state") in network_recovery.ACTIVE_STATES):
                        network_recovery.stop_recovery(execution, "cancelled")
                        execution["cancel_requested_at"] = datetime.now(timezone.utc).isoformat()
                        if execution.get("status") not in ("pending", "ready", "running", "preparing"):
                            selected.append(execution)
                    if not execution.get("cloud_attempt_id") and execution.get("status") in ("pending", "ready", "running", "preparing"):
                        selected.append(execution)
        if execution_id is not None and not found:
            raise KeyError("Execution not found")
        if any(e.get("status") in ("running", "preparing") and e["execution_id"] not in _queue_execution_tasks for e in selected):
            raise RuntimeError("An interrupted execution is awaiting recovery. Refresh the queue and try again.")
        now = datetime.now(timezone.utc).isoformat()
        for execution in selected:
            execution["cancel_requested_at"] = now
            if execution.get("status") in ("pending", "ready"):
                execution["status"] = "cancelled"
                execution["stage"] = "cancelled"
                execution["ended_at"] = now
                execution.setdefault("stage_history", []).append({"stage": "cancelled", "timestamp": now, "reason": "user_cancel_all"})
        if selected and not save_posting_queue(queue):
            raise OSError("Could not persist schedule cancellation")
        return selected

    selected = with_queue_claim_lock(cancel_schedule)
    prepared = [e for e in selected if e.get("status") == "cancelled" and e.get("container_owner_token")]
    tasks = [_queue_execution_tasks[e["execution_id"]] for e in selected if e["execution_id"] in _queue_execution_tasks]
    live_tasks = set()
    for execution in selected:
        if (execution["execution_id"] in live_execution_ids
                and execution.get("status") in ("running", "preparing")):
            # Task cancellation would interrupt the browser's End live flow.
            # Fence the stop to this execution so another session cannot be stopped.
            from backend.services.live_service import stop_live
            stop_live(execution["profile_id"], execution["execution_id"])
            live_tasks.add(_queue_execution_tasks[execution["execution_id"]])
    for task in tasks:
        if task in live_tasks:
            continue
        if not task.cancelling():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    # Ready preparations can retain an owned container between scheduler slots.
    for execution in prepared:
        await lifecycle.release(execution["profile_id"], execution["container_owner_token"], _stop_container_with_retries)
    updated_queue = load_posting_queue()
    for execution in selected:
        updated = find_queue_execution(updated_queue, execution["execution_id"])
        if updated and updated["execution"].get("status") in ("pending", "ready", "running", "preparing"):
            raise OSError("Some cancellation results could not be persisted. Refresh the queue to check their recovery status.")
    return {"success": True, "cancelled": len(selected), "message": f"Stopped and cancelled {len(selected)} scheduled executions. Interrupted publication may require review."}


PREPARATION_HANDOFF_SECONDS = 120.0
CONTAINER_STOP_RETRY_DELAYS = (0.0, 2.0, 5.0)
PREPARATION_EXIT_TIMEOUT = 5.0


def preparation_result_context(execution):
    lease = execution.get('scheduler_lease') or {}
    return dict(execution_id=execution['execution_id'], profile_id=execution['profile_id'],
                lease_id=lease['lease_id'], owner_token=execution.get('container_owner_token'))

def is_task_process_active(record: dict | None) -> bool:
    # Live owns its publisher slot until encoder/container cleanup completes,
    # including the interval after a terminal result has been persisted.
    if record and record.get("task") == "live" and record.get("lifecycle_active") is True:
        return True
    if not record or record.get("status") != "running":
        return False
    if record.get("lifecycle_active") is True:
        return True
    proc = record.get("process")
    return bool(proc and proc.returncode is None)

JOB_NAMES = {"warming": "a warm-up", "comment": "a comment", "preparation": "getting a post ready",
             "live": "a live video", "reel": "a reel post"}


def running_job(profile_id: str) -> str | None:
    """What the account is doing right now, e.g. "a warm-up", or None when it is idle."""
    record = active_automation_tasks.get(profile_id)
    if not is_task_process_active(record):
        return None
    return JOB_NAMES.get(record.get("task"), "a post")


def active_in_memory_scheduler_leases() -> list[dict]:
    leases = []
    for record in list(active_automation_tasks.values()):
        if is_task_process_active(record) and is_lease_active(record.get("scheduler_lease")):
            leases.append(record["scheduler_lease"])
    return leases

def current_scheduler_snapshot(queue: dict | None = None) -> dict:
    if queue is None:
        queue = load_recent_queue()
    return scheduler_snapshot(queue, active_in_memory_scheduler_leases(), get_scheduler_config())

def serialize_task_state(task: dict | None) -> dict:
    if not task:
        return {"status": "idle", "logs": []}
    return {k: v for k, v in task.items() if k != "process"}

def normalize_stored_log(line: str, profile_id: str) -> dict:
    val = str(line or "").strip()
    match = re.match(r"^\[(.*?)\]\s*\[(.*?)\]\s*\[(.*?)\]\s*(.*)$", val)
    if match:
        return {"timestamp": match.group(1), "profile_id": match.group(2), "level": match.group(3), "message": match.group(4)}
    is_stderr = val.startswith("[STDERR]")
    return {
        "timestamp": "",
        "profile_id": profile_id,
        "level": "WARN" if is_stderr else "INFO",
        "message": val[8:].strip() if is_stderr else val,
    }

def latest_queue_task_state(profile_id: str) -> dict | None:
    queue = load_posting_queue()
    candidates = []
    for batch in queue.get("daily_batches", []):
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                if execution.get("profile_id") == profile_id:
                    task = "warming" if post.get("type") == "warming" else ("reel" if post.get("type") == "reel" else "post")
                    candidates.append({"execution": execution, "task": task})

    if not candidates:
        return None

    def sort_key(item):
        ex = item["execution"]
        ts = ex.get("started_at") or ex.get("published_at") or ex.get("scheduled_at") or ""
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0.0

    candidates.sort(key=sort_key, reverse=True)
    target = candidates[0]
    execution = target["execution"]
    task = target["task"]

    active = active_automation_tasks.get(profile_id)
    is_proc_active = is_task_process_active(active)
    raw_status = execution.get("status", "idle")
    if raw_status == "running" and not is_proc_active:
        raw_status = "stopped"

    status_map = {
        "pending": "idle",
        "ready": "idle",
        "preparing": "running",
        "running": "running",
        "published": "completed",
        "completed": "completed",
        "failed": "failed",
        "failed_before_publish": "failed",
        "failed_after_publish": "failed",
        "uncertain": "uncertain",
        "needs_review": "uncertain",
        "stopped": "stopped",
    }

    logs = [normalize_stored_log(l, profile_id) for l in execution_logs(execution)[-300:]]

    return {
        "profile_id": profile_id,
        "task": task,
        "status": status_map.get(raw_status, "idle"),
        "started_at": execution.get("started_at") or execution.get("scheduled_at"),
        "ended_at": execution.get("ended_at") or execution.get("published_at"),
        "logs": logs,
        "error": execution.get("error"),
        "evidence_dir": execution.get("evidence_dir"),
        "execution_id": execution.get("execution_id"),
        "source": "queue",
    }

# Container readiness and lifecycle helpers
async def run_profile_lifecycle_action(profile_id: str, action: str, timeout_sec: float = 90.0) -> str:
    ensure_not_android(profile_id, "Browser automation")
    if action == "start":
        from backend.services.storage_housekeeping import wait_for_cache_trim
        await wait_for_cache_trim(profile_id)
    try:
        result = await run_profile_launcher(profile_id, action, timeout=timeout_sec)
    except TimeoutError as exc:
        raise TimeoutError(f"Lifecycle action '{action}' on {profile_id} timed out") from exc
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()

async def ensure_profile_container_ready(profile_id: str) -> dict:
    lifecycle.mark_used(profile_id, lifecycle.OWNER_TOKEN.get())
    original_status = await asyncio.to_thread(get_container_status, profile_id)
    if original_status == "paused":
        await run_profile_lifecycle_action(profile_id, "unpause")
    elif original_status != "running":
        await run_profile_lifecycle_action(profile_id, "start")

    deadline = time.time() + 45.0
    container_name = f"isolated_{profile_id}"
    while time.time() < deadline:
        if await asyncio.to_thread(get_container_status, profile_id) != "running":
            await asyncio.sleep(0.75)
            continue
        try:
            chk = await asyncio.create_subprocess_exec(
                "docker", "exec", "-u", "chromeuser", "-e", "DISPLAY=:99",
                container_name, "sh", "-lc", "xdotool search --onlyvisible --class google-chrome | head -1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout_b, _ = await asyncio.wait_for(chk.communicate(), timeout=3.0)
            window_id = stdout_b.decode("utf-8", errors="replace").strip()
            if window_id:
                if original_status not in ("running", "paused"):
                    # A fresh container runs the saved settings, so "Restart needed" no longer applies.
                    await asyncio.to_thread(record_effective_profile_environment, profile_id)
                return {"started": original_status != "running", "status": "running"}
        except asyncio.CancelledError:
            if 'chk' in locals() and chk.returncode is None:
                chk.kill()
                await chk.wait()
            raise
        except Exception:
            if 'chk' in locals() and chk.returncode is None:
                chk.kill()
                await chk.wait()
        await asyncio.sleep(0.75)
    raise RuntimeError(f"Container {container_name} started but Chrome was not ready within 45 seconds")

async def _stop_container_with_retries(profile_id: str) -> dict:
    last_error = None
    for attempt, delay in enumerate(CONTAINER_STOP_RETRY_DELAYS, start=1):
        if delay:
            await asyncio.sleep(delay)
        try:
            if await asyncio.to_thread(get_container_status, profile_id, strict=True) == "stopped":
                return {"stopped": True, "already_stopped": True, "attempts": attempt}
            await run_profile_lifecycle_action(profile_id, "stop")
            if await asyncio.to_thread(get_container_status, profile_id, strict=True) != "stopped":
                raise RuntimeError("Container is still running after Stop")
            return {
                "stopped": True,
                "already_stopped": False,
                "attempts": attempt,
            }
        except Exception as error:
            last_error = error
    raise RuntimeError(
        f"Could not stop container for {profile_id} after {len(CONTAINER_STOP_RETRY_DELAYS)} attempts: {last_error}"
    )


async def stop_profile_container_after_report(profile_id: str) -> dict:
    return await lifecycle.release(profile_id, lifecycle.OWNER_TOKEN.get(), _stop_container_with_retries)


async def _terminate_owned_worker(profile_id, token):
    record = active_automation_tasks.get(profile_id)
    if not record or record.get("container_owner_token") != token:
        return
    proc = record.get("process")
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=2)
        except asyncio.TimeoutError:
            proc.kill()
            await asyncio.wait_for(proc.wait(), timeout=5)
        except ProcessLookupError:
            pass
    if record.get("status") == "running":
        record["status"] = "stale"
        record["error"] = "Container ownership expired or automation was interrupted"
    record["lifecycle_active"] = False


def _owned_worker_alive(profile_id, token) -> bool:
    """This manager still runs the worker that holds `token` for the profile."""
    record = active_automation_tasks.get(profile_id)
    # A worker already marked stale is being stopped; let recovery finish it.
    if not record or record.get("container_owner_token") != token or record.get("status") != "running":
        return False
    proc = record.get("process")
    return bool(proc is not None and proc.returncode is None)


async def cleanup_orphaned_automation_containers(force: bool = False) -> dict:
    await lifecycle.recover(_stop_container_with_retries, _terminate_owned_worker, force=force,
                            worker_alive=_owned_worker_alive)
    return {"remaining": len(lifecycle.snapshot())}


# Task Runner implementations
async def launch_manual_automation(
    profile_id: str,
    task: str,
    scrolls: int | None = None,
    caption: str | None = None,
    comment_link: str | None = None,
    media: str | None = None,
    brain_version: str | None = None,
    warming_options: dict | None = None,
) -> dict:
    if task not in ("warming", "post", "reel", "comment"):
        raise ValueError(f"Invalid task '{task}'. Allowed: warming, post, reel, comment")

    if task == "warming":
        warming_options = normalize_warming_options(warming_options)

    existing = active_automation_tasks.get(profile_id)
    if is_task_process_active(existing):
        raise RuntimeError(f"Automation is already running for profile '{profile_id}'")

    profile_dir = PROFILES_DIR / profile_id
    if not profile_dir.exists():
        raise FileNotFoundError(f"Profile '{profile_id}' not found")
    ensure_not_android(profile_id, "Automation")

    slot_kind = "preparer" if task == "warming" else "publisher"
    scheduler_cfg = get_scheduler_config()
    slot_check = can_acquire_scheduler_slot(
        load_posting_queue(),
        active_in_memory_scheduler_leases(),
        slot_kind,
        profile_id,
        scheduler_cfg,
    )
    if not slot_check["allowed"]:
        return {
            "error": f"Scheduler capacity unavailable: {slot_check['reason']}",
            "scheduler": slot_check["snapshot"],
            "status_code": 409,
        }

    now_ms = time.time() * 1000
    now_iso = datetime.now(timezone.utc).isoformat()
    manual_lease = {
        "lease_id": str(uuid.uuid4()),
        "owner_id": MANAGER_INSTANCE_ID,
        "kind": slot_kind,
        "profile_id": profile_id,
        "claimed_at": now_iso,
        "heartbeat_at": now_iso,
        "expires_at": datetime.fromtimestamp((now_ms + scheduler_cfg["lease_ttl_ms"]) / 1000, tz=timezone.utc).isoformat(),
    }

    runner_script = AUTOMATION_RUNNER
    args = ["-u", str(runner_script), "--profile", profile_id, "--task", task]

    brain_id = "facebook_post" if task == "post" else ("facebook_reel" if task == "reel" else None)
    brain_pin = await asyncio.to_thread(resolve_brain_pin, brain_id, brain_version) if brain_id else None
    if brain_pin:
        args.extend(["--brain-version", brain_pin["directory"]])
    if task == "warming":
        args.extend(["--warming-options", json.dumps(warming_options)])
    if scrolls is not None:
        args.extend(["--scrolls", str(scrolls)])
    if caption:
        args.extend(["--caption", caption])
    if comment_link:
        args.extend(["--comment-link", comment_link])
    if media:
        args.extend(["--media", media])

    task_record = {
        "profile_id": profile_id,
        "task": task,
        "status": "running",
        "started_at": now_iso,
        "ended_at": None,
        "logs": [],
        "result": None,
        "error": None,
        "process": None,
        "scheduler_lease": manual_lease,
        "brain": brain_pin,
        "last_activity_at": now_iso,
    }
    token = lifecycle.acquire(profile_id, "manual:" + manual_lease["lease_id"])
    task_record["container_owner_token"] = token
    active_automation_tasks[profile_id] = task_record
    context_token = lifecycle.OWNER_TOKEN.set(token)
    try:
        asyncio.create_task(_run_manual_subprocess(profile_id, args, task_record))
    finally:
        lifecycle.OWNER_TOKEN.reset(context_token)
    return serialize_task_state(task_record)

async def _launch_runner(profile_id: str, args: list[str], env: dict):
    with runner_input(PROFILES_DIR / profile_id) as context:
        return await asyncio.create_subprocess_exec(
            str(AUTOMATION_PYTHON), *args, "--context-stdin", cwd=str(ROOT_DIR), env=env,
            stdin=context, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )


async def _run_manual_subprocess(profile_id: str, args: list[str], task_record: dict):
    try:
        lifecycle.mark_used(profile_id, lifecycle.OWNER_TOKEN.get())
        proc = await _launch_runner(profile_id, args, automation_worker_env())
        task_record["process"] = proc

        async def read_stdout():
            async for line_b in _iter_process_lines(proc.stdout):
                line = line_b.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        parsed = json.loads(line)
                        if isinstance(parsed, dict) and ("success" in parsed or "profile_id" in parsed):
                            task_record["result"] = parsed
                            continue
                    except Exception:
                        pass
                task_record["logs"].append(normalize_stored_log(line, profile_id))
                if len(task_record["logs"]) > 300:
                    task_record["logs"].pop(0)

        async def read_stderr():
            async for line_b in _iter_process_lines(proc.stderr):
                line = line_b.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
                task_record["logs"].append(normalize_stored_log(f"[STDERR] {line}", profile_id))
                if len(task_record["logs"]) > 300:
                    task_record["logs"].pop(0)

        await asyncio.gather(read_stdout(), read_stderr())
        code = await proc.wait()

        ended_at = datetime.now(timezone.utc).isoformat()
        task_record["ended_at"] = ended_at
        task_record["process"] = None
        task_record["last_scheduler_lease"] = task_record.get("scheduler_lease")
        task_record["scheduler_lease"] = None

        res = task_record.get("result") or {}
        res_status = res.get("status")
        if task_record["status"] == "stopped":
            task_record["logs"].append(normalize_stored_log(f"[{ended_at}] [{profile_id}] [INFO] Task stopped by user.", profile_id))
        elif res_status and res_status.startswith("skipped_"):
            task_record["status"] = res_status
            task_record["error"] = res.get("error")
        elif res_status in ("needs_review", "uncertain") or code == 2:
            task_record["status"] = "needs_review" if res_status == "needs_review" else "uncertain"
            task_record["error"] = res.get("error") or "Publication requires operator review or could not be visually confirmed"
        elif code == 0:
            task_record["status"] = "completed"
            if task_record.get("task") == "warming":
                from backend.services import facebook_page
                facebook_page.record_from_result(profile_id, res)
        else:
            task_record["status"] = "failed"
            task_record["error"] = res.get("error") or f"Task failed with exit code {code}"
    except Exception as err:
        task_record["ended_at"] = datetime.now(timezone.utc).isoformat()
        task_record["status"] = "failed"
        task_record["error"] = str(err)
        task_record["scheduler_lease"] = None
    finally:
        try:
            await _terminate_owned_worker(profile_id, task_record["container_owner_token"])
        except Exception as error:
            task_record["worker_cleanup_error"] = str(error)
        task_record["process"] = None
        try:
            task_record["container_cleanup"] = await stop_profile_container_after_report(profile_id)
            task_record["container_stopped_at"] = datetime.now(timezone.utc).isoformat()
            task_record["container_cleanup_error"] = None
        except Exception as cleanup_error:
            task_record["container_cleanup_error"] = str(cleanup_error)

def stop_automation_task(profile_id: str) -> dict:
    record = active_automation_tasks.get(profile_id)
    if record and record.get("task") == "live":
        from backend.services.live_service import stop_live
        return stop_live(profile_id)
    if not record or not is_task_process_active(record):
        raise RuntimeError(f"No active automation running for profile '{profile_id}'")

    record["status"] = "stopped"
    proc = record.get("process")
    if proc:
        try:
            proc.terminate()
        except Exception:
            pass

        async def _kill_later():
            await asyncio.sleep(2.0)
            try:
                if proc.returncode is None:
                    proc.kill()
            except Exception:
                pass
        asyncio.create_task(_kill_later())

    return {"success": True, "message": f"Terminated automation for profile '{profile_id}'"}

# Queue Claim & Execution Functions
def claim_queue_execution(execution_id: str, kind: str = "publisher") -> dict:
    def _claim_fn():
        queue = load_queue_for(execution_id)
        match = find_queue_execution(queue, execution_id)
        if not match:
            raise RuntimeError("Execution not found")
        target_exec = match["execution"]
        target_post = match["post"]
        target_batch = match["batch"]

        if target_exec.get("status") == "cancelled":
            raise RuntimeError("Execution was cancelled")

        from backend.services.account_hold import paused_reason
        paused = paused_reason(target_exec.get("profile_id", ""))
        if paused == "on_hold":
            raise RuntimeError("Account is on hold")
        if paused == "travelling":
            raise RuntimeError("Account is travelling to its new proxy's location")

        from backend.services.queue_network_recovery import proxy_measurement_active
        if proxy_measurement_active(queue, target_exec, time.time()):
            raise RuntimeError("Proxy measurement is in progress")

        if target_exec.get("network_recovery"):
            from backend.services.queue_network_recovery import current_fingerprint
            recovery = target_exec["network_recovery"]
            if (not network_recovery.retry_admitted(target_exec, time.time())
                    or (recovery.get("state") == "ready"
                        and current_fingerprint(target_exec) != recovery.get("proxy_fingerprint"))):
                raise RuntimeError("Network recovery is not ready for dispatch")

        if not cloud_execution_allowed(target_exec):
            raise RuntimeError("Cloud attempt is not authorized for dispatch")
        if kind == "publisher" and _publish_intent_exists(target_exec):
            raise RuntimeError("Publication intent already exists; review the original attempt")

        standalone_warming = target_post.get("type") == "warming"
        prep_mode = target_exec.get("preparation_mode") or "off"

        if kind == "preparer" and not standalone_warming and (prep_mode == "off" or target_exec.get("preparation_status") != "pending"):
            err = RuntimeError("Execution does not require passive preparation")
            err.schedulerReason = "preparation_not_pending"
            raise err

        if kind == "publisher" and prep_mode != "off" and target_exec.get("preparation_status") != "ready":
            err = RuntimeError("Execution is not ready for the publisher slot")
            err.schedulerReason = "preparation_not_ready"
            raise err

        if target_exec.get("container_cleanup_in_progress"):
            err = RuntimeError("Container cleanup is in progress")
            err.schedulerReason = "container_cleanup_in_progress"
            raise err

        iteration_check = batch_iteration_availability(
            target_batch,
            target_execution=target_exec,
        )
        if not iteration_check["allowed"]:
            err = RuntimeError(f"Batch iteration is not ready: {iteration_check['reason']}")
            err.schedulerReason = iteration_check["reason"]
            raise err

        lease_id = str(uuid.uuid4())
        claim = claim_execution_lease(
            queue, target_exec,
            lease_id=lease_id,
            owner_id=MANAGER_INSTANCE_ID,
            kind=kind,
            config=get_scheduler_config(),
            additional_leases=active_in_memory_scheduler_leases(),
            workload='live' if target_post.get('type') == 'live' else 'post',
            device="phone" if android_jobs.phone_of(target_exec.get("profile_id", "")) else "pc",
        )
        if not claim["claimed"]:
            err = RuntimeError(f"Scheduler could not claim execution: {claim['reason']}")
            err.schedulerReason = claim["reason"]
            raise err

        token = lifecycle.OWNER_TOKEN.get()
        if not token:
            raise RuntimeError("Missing automation ownership context")
        if target_post.get("type") == "live":
            lifecycle.acquire(target_exec["profile_id"], execution_id, token, deadline_seconds=4 * 60 * 60 + 600)
        else:
            lifecycle.acquire(target_exec["profile_id"], execution_id, token)
        now_iso = datetime.now(timezone.utc).isoformat()
        target_exec["status"] = "preparing" if (kind == "preparer" and not standalone_warming) else "running"
        target_exec["started_at"] = now_iso
        target_exec["ended_at"] = None
        target_exec["error"] = None
        target_exec["logs"] = []
        if kind == 'publisher':
            target_exec['evidence_dir'] = None
        recovery = target_exec.get("network_recovery")
        if kind == "publisher" and recovery and recovery.get("state") == "ready":
            recovery.update(state="retrying", retry_count=recovery["retry_count"] + 1,
                            retry_started_at=now_iso, retry_id=str(uuid.uuid4()))

        history = target_exec.get("stage_history")
        if not isinstance(history, list):
            history = []
            target_exec["stage_history"] = history

        stage_name = "warming" if standalone_warming else ("preparing" if kind == "preparer" else "running")
        target_exec["stage"] = stage_name
        history.append({
            "stage": stage_name,
            "timestamp": now_iso,
            "reason": f"{kind}_scheduler_lease_claimed",
            "lease_id": lease_id,
        })
        target_exec["stage_updated_at"] = now_iso
        target_exec["automation_container_owned"] = True
        target_exec["container_owner_schema"] = 1
        target_exec["container_owner_token"] = token
        target_exec["container_handoff_expires_at"] = None

        if not save_posting_queue(queue):
            raise RuntimeError("Failed to persist scheduler claim")
        return {"targetExec": target_exec, "targetPost": target_post, "leaseId": lease_id, "lease": claim["lease"]}

    return with_queue_claim_lock(_claim_fn)

async def _execute_queue_preparation_inner(execution_id: str):
    claim_res = claim_queue_execution(execution_id, "preparer")
    target_exec = claim_res["targetExec"]
    lease_id = claim_res["leaseId"]
    lease = claim_res["lease"]
    profile_id = target_exec["profile_id"]

    runner_script = AUTOMATION_RUNNER
    args = [
        "-u", str(runner_script),
        "--profile", profile_id,
        "--task", "preparation",
        "--preparation-mode", target_exec.get("preparation_mode", "brief"),
    ]

    now_iso = datetime.now(timezone.utc).isoformat()
    task_record = {
        "profile_id": profile_id,
        "task": "preparation",
        "status": "running",
        "started_at": now_iso,
        "ended_at": None,
        "logs": [],
        "result": None,
        "current_stage": "preparing",
        "error": None,
        "process": None,
        "lifecycle_active": True,
        "queue_execution_id": execution_id,
        "scheduler_lease": lease,
        "last_activity_at": now_iso,
    }
    task_record["container_owner_token"] = lifecycle.OWNER_TOKEN.get()
    active_automation_tasks[profile_id] = task_record

    try:
        container_readiness = await ensure_profile_container_ready(profile_id)
        task_record["container_started_by_queue"] = container_readiness["started"]
        task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
        task_record["lifecycle_active"] = False
    except Exception as error:
        task_record["lifecycle_active"] = False
        task_record["status"] = "failed"
        task_record["error"] = str(error)
        task_record["scheduler_lease"] = None
        task_record["ended_at"] = datetime.now(timezone.utc).isoformat()

        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            queue = load_queue_for(execution_id)
            match = find_queue_execution(queue, execution_id)
            if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                match["execution"]["status"] = "failed_before_publish"
                match["execution"]["stage"] = "failed_before_publish"
                match["execution"]["preparation_status"] = "failed"
                match["execution"]["error"] = f"Container startup failed: {error}"
                match["execution"]["ended_at"] = task_record["ended_at"]
                release_execution_lease(match["execution"], lease_id)
                save_posting_queue(queue)

        try:
            await stop_profile_container_after_report(profile_id)
        except Exception:
            pass
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": False, "status": "failed_before_publish", "error": str(error)}

    # The worker writes this lease-fenced result before emitting final stdout,
    # so a manager interruption cannot lose a successful preparation result.
    worker_env = automation_worker_env()
    worker_env['AUTOMATION_PREPARATION_CONTEXT'] = json.dumps(preparation_result_context(target_exec))
    terminal_result = asyncio.Event()
    preparation_committed = False

    # Spawn process
    proc = await _launch_runner(profile_id, args, worker_env)
    task_record["process"] = proc

    async def read_out():
        nonlocal preparation_committed
        async for line_b in _iter_process_lines(proc.stdout):
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and ("status" in parsed or "success" in parsed):
                        task_record["result"] = parsed
                        if parsed.get('status') == 'completed' and parsed.get('success') is True:
                            preparation_committed = await asyncio.to_thread(
                                complete_queue_preparation, execution_id, lease_id, parsed)
                            terminal_result.set()
                        continue
                except Exception:
                    pass
            task_record["logs"].append(normalize_stored_log(line, profile_id))
            stage_match = re.match(r"^\[(.*?)\]\s*\[(.*?)\]\s*\[STAGE\]\s*Execution stage:\s*([a-z_]+)\s*$", line, re.IGNORECASE)
            if stage_match:
                stage = 'ready' if stage_match.group(3) == 'completed' else stage_match.group(3)
                task_record["current_stage"] = stage
                # Awaited before the next line, so stages are saved in order.
                await asyncio.to_thread(persist_queue_execution_stage, execution_id, stage, stage_match.group(1), lease_id)

    async def read_err():
        async for line_b in _iter_process_lines(proc.stderr):
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            task_record["logs"].append(normalize_stored_log(f"[STDERR] {line}", profile_id))

    readers = asyncio.gather(read_out(), read_err())

    async def finish_worker():
        await readers
        return await proc.wait()

    worker_wait = asyncio.create_task(finish_worker())
    terminal_wait = asyncio.create_task(terminal_result.wait())
    code = None
    try:
        await asyncio.wait((worker_wait, terminal_wait), return_when=asyncio.FIRST_COMPLETED)
        if terminal_result.is_set():
            try:
                await asyncio.wait_for(asyncio.shield(worker_wait), PREPARATION_EXIT_TIMEOUT)
            except asyncio.TimeoutError:
                task_record['logs'].append('Preparation reported completion; stopping worker that did not exit after completion.')
                if proc.returncode is None:
                    proc.terminate()
                try:
                    await asyncio.wait_for(asyncio.shield(worker_wait), timeout=2)
                except asyncio.TimeoutError:
                    if proc.returncode is None:
                        proc.kill()
                    code = await asyncio.wait_for(proc.wait(), timeout=2)
                    # A descendant can inherit a pipe after the worker exits.
                    # Do not let that pipe delay the completed preparation.
                    readers.cancel()
                    worker_wait.cancel()
        if code is None:
            code = await worker_wait
    finally:
        terminal_wait.cancel()
        if not worker_wait.done():
            worker_wait.cancel()
        if not readers.done():
            readers.cancel()

    ended_at = datetime.now(timezone.utc).isoformat()
    task_record["ended_at"] = ended_at
    task_record["process"] = None
    res = task_record.get("result") or {}
    reported_status = res.get("status")

    if not preparation_committed:
        preparation_committed = complete_queue_preparation(execution_id, lease_id, res)
    if preparation_committed:
        task_record['status'] = 'completed'
        task_record['scheduler_lease'] = None
        asyncio.create_task(_delayed_dispatch(100))
        return {'success': True, 'status': 'completed', 'code': code}

    task_record["status"] = reported_status if reported_status and reported_status.startswith("skipped_") else "failed"

    saved = False
    with _QUEUE_IO_LOCK:  # read and save as one step; what follows may wait, so it runs after
        updated_queue = load_queue_for(execution_id)
        match = find_queue_execution(updated_queue, execution_id)
        if match and (match["execution"].get("scheduler_lease") or {}).get("lease_id") == lease_id:
            ex = match["execution"]
            ex["ended_at"] = ended_at
            ex["preparation_telemetry"] = res.get("telemetry") or None
            ex['preparation_evidence_dir'] = res.get('evidence_dir')
            ex['evidence_dir'] = res.get('evidence_dir')
            if res.get("facebook_identity") in ("page", "personal"):
                ex["facebook_identity"] = res["facebook_identity"]
            ex['logs'] = res.get('logs') or task_record['logs']

            if reported_status and reported_status.startswith("skipped_"):
                ex["status"] = reported_status
                ex["stage"] = reported_status
                ex["preparation_status"] = "skipped"
                ex["error"] = res.get("error") or None
            elif has_publication_evidence(ex):
                apply_interrupted_execution_recovery(ex)
            else:
                ex["status"] = "failed_before_publish"
                ex["stage"] = "failed_before_publish"
                ex["preparation_status"] = "failed"
                ex["error"] = res.get("error") or f"Preparation did not provide a safely committed completion result (exit code {code})"

            release_execution_lease(ex, lease_id)
            save_posting_queue(updated_queue)
            saved = True
    if saved:

        if ex['status'] != 'ready':
            try:
                await stop_profile_container_after_report(profile_id)
            except Exception:
                pass

        asyncio.create_task(_delayed_dispatch(100))
    return {"success": False, "status": task_record['status'], "code": code}


def _hand_auto_visit_to_post(profile_id, token, visit_id, result) -> bool:
    """A visit that gave way to its own account's post keeps the browser for it.

    The post then counts as prepared, like a person who scrolls and then posts.
    """
    from backend.services import auto_warming
    request = auto_warming.clear_yield(profile_id) or {}
    target_id = request.get("handoff_to")
    if not (target_id and result.get("success")):
        return False
    with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
        queue = load_queue_for(target_id)
        target = find_queue_execution(queue, target_id)
        if not target or target["execution"].get("profile_id") != profile_id or target["execution"].get("status") != "pending":
            return False
        from backend.services.adaptive_runtime import handoff_seconds
        seconds = handoff_seconds(PREPARATION_HANDOFF_SECONDS)
        if not lifecycle.handoff(profile_id, token, seconds, execution_id=target_id):
            return False
        execution = target["execution"]
        now = datetime.now(timezone.utc).isoformat()
        if execution.get("preparation_status") == "pending":
            execution.update(status="ready", stage="ready", preparation_status="ready", preparation_ended_at=now)
        execution["container_handoff_expires_at"] = datetime.fromtimestamp(time.time() + seconds, tz=timezone.utc).isoformat()
        execution.setdefault("stage_history", []).append({"stage": execution["stage"], "timestamp": now,
                                                          "reason": "warmed_by_auto_visit", "visit_id": visit_id})
        execution["stage_updated_at"] = now
        save_posting_queue(queue)
    return True


async def _run_owned_queue(execution_id, action, *args, preparation=False):
    if execution_id in _queue_execution_tasks:
        raise RuntimeError("Execution is already running")
    queue = load_queue_for(execution_id)
    match = find_queue_execution(queue, execution_id)
    profile_id = match["execution"].get("profile_id") if match else None
    token = uuid.uuid4().hex
    context_token = lifecycle.OWNER_TOKEN.set(token)
    hold = False
    cancelled = False
    _queue_execution_tasks[execution_id] = asyncio.current_task()
    try:
        result = await action(execution_id, *args)
        if not preparation and profile_id and match and match["post"].get("type") == "warming":
            hold = _hand_auto_visit_to_post(profile_id, token, execution_id, result)
        if preparation and result.get("success") and profile_id:
            with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
                prepared_queue = load_queue_for(execution_id)
                prepared = find_queue_execution(prepared_queue, execution_id)
                if prepared and prepared["execution"].get("status") == "ready":
                    from backend.services.adaptive_runtime import handoff_seconds
                    handoff_for = handoff_seconds(PREPARATION_HANDOFF_SECONDS)
                    hold = lifecycle.handoff(profile_id, token, handoff_for)
                    if hold:
                        prepared['execution']['container_handoff_expires_at'] = datetime.fromtimestamp(
                            time.time() + handoff_for, tz=timezone.utc,
                        ).isoformat()
                        save_posting_queue(prepared_queue)
        return result
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        try:
            if profile_id and not hold:
                try:
                    await _terminate_owned_worker(profile_id, token)
                except Exception as error:
                    print(f"Worker termination failed for {profile_id}: {error}")
                try:
                    await lifecycle.release(profile_id, token, _stop_container_with_retries)
                except Exception as error:
                    print(f"Container cleanup failed for {profile_id}: {error}")
        finally:
            if cancelled:
                with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
                    queue = load_queue_for(execution_id)
                    interrupted = find_queue_execution(queue, execution_id)
                    if interrupted:
                        ex = interrupted["execution"]
                        if ex.get("container_owner_token") == token and (
                            ex.get("status") in ("running", "preparing")
                            or (preparation and ex.get('status') == 'ready')
                        ):
                            apply_interrupted_execution_recovery(ex)
                            if ex["status"] == "failed_before_publish" or interrupted["post"].get("type") == "warming":
                                ex["status"] = ex["stage"] = "cancelled"
                            ex["stage_history"][-1]["reason"] = "user_cancel_all"
                            lease_id = (ex.get("scheduler_lease") or {}).get("lease_id")
                            if lease_id:
                                release_execution_lease(ex, lease_id)
                            if not save_posting_queue(queue):
                                print(f"Could not persist cancellation result for {execution_id}")
                        record = active_automation_tasks.get(profile_id)
                        if record and record.get("container_owner_token") == token:
                            record["status"] = ex.get("status", "stopped")
                            record["ended_at"] = datetime.now(timezone.utc).isoformat()
                            record["scheduler_lease"] = None
            _queue_execution_tasks.pop(execution_id, None)
            lifecycle.OWNER_TOKEN.reset(context_token)


async def execute_queue_preparation(execution_id: str):
    return await _run_owned_queue(execution_id, _execute_queue_preparation_inner, preparation=True)

async def _execute_queue_item_inner(execution_id: str, scheduler_kind: str = "publisher"):
    claim_res = claim_queue_execution(execution_id, scheduler_kind)
    target_exec = claim_res["targetExec"]
    target_post = claim_res["targetPost"]
    lease_id = claim_res["leaseId"]
    lease = claim_res["lease"]
    profile_id = target_exec["profile_id"]

    if android_jobs.phone_of(profile_id):
        return await android_jobs.execute_queue_phone(claim_res)

    if target_post.get("type") == "warming" and (target_post.get("warming_options") or {}).get("add_email"):
        # Update email has only a phone flow so far; never let it fall through to a plain PC warm-up.
        reason = "Update email runs on phone accounts only for now."
        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            queue = load_queue_for(execution_id)
            match = find_queue_execution(queue, execution_id)
            if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                match["execution"].update(status="skipped_unsupported", stage="skipped_unsupported", error=reason,
                                          ended_at=datetime.now(timezone.utc).isoformat())
                release_execution_lease(match["execution"], lease_id)
                save_posting_queue(queue)
        from backend.services import email_update
        email_update.record_result(profile_id, execution_id, "skipped_unsupported", None, reason)
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": False, "status": "skipped_unsupported", "error": reason}

    if target_post.get("type") == "warming" and (target_post.get("warming_options") or {}).get("create_page"):
        # Create Page has only a phone flow; never let it fall through to a plain PC warm-up.
        reason = "Create Page runs on phone accounts only."
        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            queue = load_queue_for(execution_id)
            match = find_queue_execution(queue, execution_id)
            if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                match["execution"].update(status="skipped_unsupported", stage="skipped_unsupported", error=reason,
                                          ended_at=datetime.now(timezone.utc).isoformat())
                release_execution_lease(match["execution"], lease_id)
                save_posting_queue(queue)
        from backend.services import page_create
        page_create.record_result(profile_id, execution_id, "skipped_unsupported", None, reason)
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": False, "status": "skipped_unsupported", "error": reason}

    phone_only = (target_post.get("warming_options") or {}) if target_post.get("type") == "warming" else {}
    if phone_only.get("switch_page") or phone_only.get("check_followers"):
        # Switch to Page and Check followers have only a phone flow; never let them fall through to a PC warm-up.
        reason = ("Switch to Page" if phone_only.get("switch_page") else "Check followers") + " runs on phone accounts only."
        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            queue = load_queue_for(execution_id)
            match = find_queue_execution(queue, execution_id)
            if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                match["execution"].update(status="skipped_unsupported", stage="skipped_unsupported", error=reason,
                                          ended_at=datetime.now(timezone.utc).isoformat())
                release_execution_lease(match["execution"], lease_id)
                save_posting_queue(queue)
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": False, "status": "skipped_unsupported", "error": reason}

    if target_post.get("type") == "live":
        from backend.services.live_service import execute_queue_live
        return await execute_queue_live(claim_res)

    runner_script = AUTOMATION_RUNNER
    task_type = "warming" if target_post.get("type") == "warming" else ("reel" if target_post.get("type") == "reel" else "post")
    args = ["-u", str(runner_script), "--profile", profile_id, "--task", task_type]

    brain_id = "facebook_post" if task_type == "post" else ("facebook_reel" if task_type == "reel" else None)
    brain_pin = await asyncio.to_thread(resolve_brain_pin, brain_id) if brain_id else None
    if brain_pin:
        args.extend(["--brain-version", brain_pin["directory"]])
        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            pin_q = load_queue_for(execution_id)
            pin_m = find_queue_execution(pin_q, execution_id)
            if pin_m and pin_m["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                pin_m["execution"]["brain"] = brain_pin
                save_posting_queue(pin_q)

    fill_page = task_type == "warming" and normalize_warming_options(target_post.get("warming_options"))["page_info"]
    if fill_page:
        # Fill Page info: the account's own browser task, given the plan's values; a warming item otherwise.
        from backend.services import page_info
        try:
            plan_file = await asyncio.to_thread(page_info.runner_plan_file, profile_id, execution_id)
        except (ValueError, OSError) as error:
            already_filled = isinstance(error, page_info.AlreadyFilled)
            status = "completed" if already_filled else "failed_before_publish"
            failure = None if already_filled else f"Page info: {error}"
            with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
                queue = load_queue_for(execution_id)
                match = find_queue_execution(queue, execution_id)
                if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                    match["execution"].update(status=status, stage=status, error=failure,
                                              ended_at=datetime.now(timezone.utc).isoformat())
                    if already_filled:
                        match["execution"]["logs"] = [str(error)]
                    release_execution_lease(match["execution"], lease_id)
                    save_posting_queue(queue)
            page_info.record_result(profile_id, execution_id, status, None, None if already_filled else str(error))
            asyncio.create_task(_delayed_dispatch(100))
            if already_filled:
                return {"success": True, "status": "completed"}
            return {"success": False, "status": "failed_before_publish", "error": str(error)}
        args = ["-u", str(runner_script), "--profile", profile_id, "--task", "page_info", "--plan", str(plan_file)]
    elif task_type == "warming":
        args.extend(["--warming-options", json.dumps(normalize_warming_options(target_post.get("warming_options")))])
        args.extend(["--scrolls", str(target_post.get("scrolls") or 4)])
    if target_exec.get("spun_caption"):
        args.extend(["--caption", target_exec["spun_caption"]])
    if target_exec.get("first_comment", target_post.get("first_comment")):
        args.extend(["--comment-link", target_exec.get("first_comment", target_post.get("first_comment"))])
    if target_post.get("media_file"):
        args.extend(["--media", target_post["media_file"]])

    now_iso = datetime.now(timezone.utc).isoformat()
    task_record = {
        "profile_id": profile_id,
        "task": task_type,
        "status": "running",
        "started_at": now_iso,
        "ended_at": None,
        "logs": [],
        "result": None,
        "current_stage": target_exec.get("stage", "running"),
        "queue_execution_id": execution_id,
        "scheduler_lease": lease,
        "brain": brain_pin,
        "last_activity_at": now_iso,
        "error": None,
        "process": None,
        "lifecycle_active": True,
    }
    task_record["container_owner_token"] = lifecycle.OWNER_TOKEN.get()
    active_automation_tasks[profile_id] = task_record

    try:
        container_readiness = await ensure_profile_container_ready(profile_id)
        task_record["container_started_by_queue"] = container_readiness["started"]
        task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
        task_record["lifecycle_active"] = False
    except Exception as error:
        task_record["lifecycle_active"] = False
        task_record["status"] = "failed"
        task_record["error"] = str(error)
        task_record["ended_at"] = datetime.now(timezone.utc).isoformat()

        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            queue = load_queue_for(execution_id)
            match = find_queue_execution(queue, execution_id)
            if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
                match["execution"]["status"] = "failed_before_publish"
                match["execution"]["stage"] = "failed_before_publish"
                match["execution"]["error"] = f"Container startup failed: {error}"
                match["execution"]["ended_at"] = task_record["ended_at"]
                release_execution_lease(match["execution"], lease_id)
                save_posting_queue(queue)
        if fill_page:
            from backend.services import page_info
            page_info.record_result(profile_id, execution_id, "failed_before_publish", None,
                                    f"Container startup failed: {error}")

        try:
            await stop_profile_container_after_report(profile_id)
        except Exception:
            pass
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": False, "status": "failed_before_publish", "error": str(error)}

    worker_env = automation_worker_env()
    worker_env["AUTOMATION_BEHAVIOR_RUN_ID"] = f"{execution_id}:{target_exec.get('retry_count', 0)}"
    worker_env['AUTOMATION_EVIDENCE_CONTEXT'] = json.dumps({
        'execution_id': execution_id, 'lease_id': lease_id,
        'owner_token': task_record['container_owner_token'],
    })
    if target_exec.get("cloud_attempt_id"):
        worker_env["CLOUD_EXECUTION_ID"] = execution_id
    else:
        worker_env.pop("CLOUD_EXECUTION_ID", None)
        worker_env["LOCAL_QUEUE_EXECUTION_ID"] = execution_id
    proc = await _launch_runner(profile_id, args, worker_env)
    task_record["process"] = proc

    stages_seen: set[str] = set()

    async def read_out():
        async for line_b in _iter_process_lines(proc.stdout):
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and ("status" in parsed or "success" in parsed):
                        task_record["result"] = parsed
                        continue
                except Exception:
                    pass
            entry = normalize_stored_log(line, profile_id)
            task_record["logs"].append(entry)
            if entry['message'].startswith('Evidence captured: ') and not task_record.get('evidence_dir'):
                screenshot = entry['message'].removeprefix('Evidence captured: ')
                if await asyncio.to_thread(persist_queue_execution_evidence, execution_id, lease_id, screenshot):
                    task_record['evidence_dir'] = str(Path(screenshot).parent.resolve())
            stage_match = re.match(r"^\[(.*?)\]\s*\[(.*?)\]\s*\[STAGE\]\s*Execution stage:\s*([a-z_]+)\s*$", line, re.IGNORECASE)
            if stage_match:
                task_record["current_stage"] = stage_match.group(3)
                stages_seen.add(stage_match.group(3))
                # Awaited before the next line, so stages (publish_clicked above all) are saved in order.
                await asyncio.to_thread(persist_queue_execution_stage, execution_id, stage_match.group(3),
                                        stage_match.group(1), lease_id)

    async def read_err():
        async for line_b in _iter_process_lines(proc.stderr):
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            task_record["logs"].append(normalize_stored_log(f"[STDERR] {line}", profile_id))

    await asyncio.gather(read_out(), read_err())
    code = await proc.wait()

    ended_at = datetime.now(timezone.utc).isoformat()
    task_record["ended_at"] = ended_at
    task_record["process"] = None
    res = task_record.get("result") or {}
    reported_status = res.get("status")
    stage = res.get("current_stage") or task_record.get("current_stage")
    # A runner stopped after Post (even after it saw the Reel published) must never look retryable.
    stages_seen.add(stage)
    stages_seen.update(item.get("stage") for item in res.get("stage_history") or [] if isinstance(item, dict))
    reached_publish = bool(stages_seen & PUBLICATION_STAGES)

    if reported_status and reported_status.startswith("skipped_"):
        final_status = reported_status
    elif reported_status == "failed_after_publish":
        final_status = "failed_after_publish"
    elif reported_status in ("needs_review", "uncertain") or reached_publish:
        final_status = "needs_review" if reported_status == "needs_review" else "uncertain"
    elif code == 0:
        final_status = "completed"
    else:
        final_status = "failed"

    task_record["status"] = final_status

    saved = False
    with _QUEUE_IO_LOCK:  # read and save as one step; what follows may wait, so it runs after
        updated_queue = load_queue_for(execution_id)
        match = find_queue_execution(updated_queue, execution_id)
        if match and match["execution"].get("scheduler_lease", {}).get("lease_id") == lease_id:
            ex = match["execution"]
            ex["ended_at"] = ended_at
            ex["stage"] = stage or ("published" if reported_status == "published" else "unknown")

            if isinstance(res.get("stage_history"), list):
                ex["stage_history"] = res["stage_history"]
            if res.get("brain") or task_record.get("brain"):
                ex["brain"] = res.get("brain") or task_record.get("brain")

            if task_type == "warming" and code == 0 and reported_status == "completed":
                ex["status"] = "completed"
                ex["stage"] = "completed"
                ex["error"] = None
                apply_warming_result(ex, res)
                from backend.services import facebook_page
                facebook_page.record_from_result(profile_id, res, execution_id)
            elif reported_status and reported_status.startswith("skipped_"):
                ex["status"] = reported_status
                ex["stage"] = reported_status
                ex["error"] = res.get("error") or None
            elif reported_status == "published":
                apply_published_result(ex, res, task_type, ended_at)
            elif reported_status == "failed_after_publish":
                ex["status"] = "failed_after_publish"
                ex["stage"] = "failed_after_publish"
                ex["error"] = res.get("error") or "Publication was not found during post-result verification"
            elif reported_status in ("needs_review", "uncertain") or code == 2 or reached_publish:
                ex["status"] = "needs_review" if reported_status == "needs_review" else "uncertain"
                ex["error"] = res.get("error") or "Publication requires operator review or could not be visually confirmed"
            else:
                ex["retry_count"] = (ex.get("retry_count") or 0) + 1
                ex["status"] = "failed_before_publish"
                ex["error"] = res.get("error") or (
                    "Runner exited without a confirmed published outcome"
                    if code == 0 else f"Runner exited with exit code {code}"
                )

            if res.get("evidence_dir"):
                ex["evidence_dir"] = res["evidence_dir"]
            if res.get("telemetry"):
                ex["telemetry"] = res["telemetry"]
            if res.get("facebook_identity") in ("page", "personal"):
                ex["facebook_identity"] = res["facebook_identity"]
            if fill_page:
                from backend.services import page_info
                ex["page_info_fields"] = res.get("fields") or {}
                page_info.record_result(profile_id, execution_id, ex["status"], res, ex.get("error"))

            ex["logs"] = [l["message"] for l in task_record["logs"]]
            network_recovery.refresh_recovery(ex, target_post.get("type"), time.time())
            release_execution_lease(ex, lease_id)
            if repair_identity_verification_skip(ex):
                task_record["status"] = ex["status"]
            save_posting_queue(updated_queue)
            saved = True
    if saved:

        cleanup = None
        cleanup_error = None
        from backend.services import auto_warming
        # A finished visit that gave way to its own account's post keeps the
        # browser open; the owner wrapper hands it to that post.
        handing_off = (task_type == "warming" and ex["status"] == "completed"
                       and bool((auto_warming.read_yields().get(profile_id) or {}).get("handoff_to")))
        if not handing_off:
            try:
                cleanup = await stop_profile_container_after_report(profile_id)
            except Exception as error:
                cleanup_error = str(error)

        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            cleanup_q = load_queue_for(execution_id)
            cl_match = find_queue_execution(cleanup_q, execution_id)
            if cl_match and handing_off:
                cl_match["execution"]["automation_container_owned"] = False
                save_posting_queue(cleanup_q)
            elif cl_match:
                cl_match["execution"]["container_stopped_at"] = datetime.now(timezone.utc).isoformat() if (cleanup and cleanup.get("stopped")) else None
                cl_match["execution"]["container_cleanup"] = cleanup
                cl_match["execution"]["container_cleanup_error"] = cleanup_error
                if cleanup:
                    cl_match["execution"]["automation_container_owned"] = False
                    cl_match["execution"]["container_handoff_expires_at"] = None
                save_posting_queue(cleanup_q)

        asyncio.create_task(_delayed_dispatch(100))
        return {"success": ex["status"] in ("published", "completed"), "status": ex["status"], "code": code}

    return {"success": False, "status": "fenced", "code": code}


async def execute_queue_item(execution_id: str, scheduler_kind: str = "publisher"):
    return await _run_owned_queue(execution_id, _execute_queue_item_inner, scheduler_kind)

async def _execute_queue_comment_retry_inner(execution_id: str, start_admission_claimed: bool = False):
    with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
        queue = load_queue_for(execution_id)
        match = find_queue_execution(queue, execution_id)
        if not match:
            raise RuntimeError("Execution not found")

        comment_text = match["execution"].get("first_comment") or match["post"].get("first_comment") or ""
        if not can_retry_first_comment(match["execution"], comment_text):
            raise RuntimeError("Comment retry is allowed only after a definite pre-submission input failure")

        profile_id = match["execution"]["profile_id"]
        if android_jobs.phone_of(profile_id):  # runs as a phone follow-up when the phone is free
            result = android_jobs.request_comment_retry(execution_id)
            asyncio.create_task(_delayed_dispatch(100))
            return result
        existing = active_automation_tasks.get(profile_id)
        if is_task_process_active(existing):
            raise RuntimeError(f"Automation is already running for profile '{profile_id}'")

        scheduler_cfg = get_scheduler_config()
        slot_check = can_acquire_scheduler_slot(
            queue, active_in_memory_scheduler_leases(), "publisher", profile_id, scheduler_cfg
        )
        if not slot_check["allowed"]:
            err = RuntimeError(f"Scheduler capacity unavailable: {slot_check['reason']}")
            err.statusCode = 409
            raise err

        if get_container_status(profile_id) != "running" and count_running_profile_containers() >= scheduler_cfg["max_active_profile_containers"]:
            err = RuntimeError("The active profile-container limit has been reached.")
            err.statusCode = 409
            raise err

        if get_container_status(profile_id) != "running" and not start_admission_claimed:
            admission = claim_container_start_admission()
            if not admission["allowed"]:
                err = RuntimeError(f"Container start delayed: {admission['reason']}.")
                err.statusCode = 409
                raise err

        now_ms = time.time() * 1000
        now_iso = datetime.now(timezone.utc).isoformat()
        lease = {
            "lease_id": str(uuid.uuid4()),
            "owner_id": MANAGER_INSTANCE_ID,
            "kind": "publisher",
            "profile_id": profile_id,
            "claimed_at": now_iso,
            "heartbeat_at": now_iso,
            "expires_at": datetime.fromtimestamp((now_ms + scheduler_cfg["lease_ttl_ms"]) / 1000, tz=timezone.utc).isoformat(),
        }
        lifecycle.acquire(profile_id, execution_id, lifecycle.OWNER_TOKEN.get())
        match["execution"]["comment_retry_status"] = "running"
        match["execution"]["comment_retry_started_at"] = now_iso
        match["execution"]["first_comment_note"] = None
        match["execution"]["automation_container_owned"] = True
        match["execution"]["container_owner_schema"] = 1
        match["execution"]["container_owner_token"] = lifecycle.OWNER_TOKEN.get()
        match["execution"]["container_handoff_expires_at"] = None
        save_posting_queue(queue)

    task_record = {
        "profile_id": profile_id,
        "task": "comment",
        "comment_retry": True,
        "queue_execution_id": execution_id,
        "status": "running",
        "started_at": now_iso,
        "ended_at": None,
        "logs": [],
        "result": None,
        "error": None,
        "process": None,
        "scheduler_lease": lease,
        "last_activity_at": now_iso,
        "lifecycle_active": True,
    }
    task_record["container_owner_token"] = lifecycle.OWNER_TOKEN.get()
    active_automation_tasks[profile_id] = task_record

    try:
        await ensure_profile_container_ready(profile_id)
        task_record["lifecycle_active"] = False
    except Exception as error:
        task_record["lifecycle_active"] = False
        task_record["status"] = "failed"
        task_record["error"] = str(error)
        with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
            failed_q = load_queue_for(execution_id)
            failed_m = find_queue_execution(failed_q, execution_id)
            if failed_m:
                failed_m["execution"]["comment_retry_status"] = "failed_to_start"
                failed_m["execution"]["comment_retry_ended_at"] = datetime.now(timezone.utc).isoformat()
                failed_m["execution"]["first_comment_note"] = f"Comment retry could not start: {error}"
                save_posting_queue(failed_q)
        try:
            await stop_profile_container_after_report(profile_id)
        except Exception:
            pass
        raise error

    runner_script = AUTOMATION_RUNNER
    args = [
        "-u", str(runner_script),
        "--profile", profile_id,
        "--task", "comment",
        "--comment-link", comment_text,
    ]
    if match["execution"].get("post_url"):
        args.extend(["--post-url", match["execution"]["post_url"]])

    proc = await _launch_runner(profile_id, args, automation_worker_env())
    task_record["process"] = proc

    async def read_out():
        async for line_b in _iter_process_lines(proc.stdout):
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and "status" in parsed:
                        task_record["result"] = parsed
                        continue
                except Exception:
                    pass
            task_record["logs"].append(normalize_stored_log(line, profile_id))

    async def read_err():
        async for line_b in _iter_process_lines(proc.stderr):
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            task_record["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            task_record["logs"].append(normalize_stored_log(f"[STDERR] {line}", profile_id))

    await asyncio.gather(read_out(), read_err())
    code = await proc.wait()

    ended_at = datetime.now(timezone.utc).isoformat()
    task_record["ended_at"] = ended_at
    task_record["process"] = None
    task_record["scheduler_lease"] = None
    task_record["status"] = "completed" if code == 0 else (task_record.get("result", {}).get("status") or "failed")

    with _QUEUE_IO_LOCK:  # read and save as one step (see with_queue_claim_lock)
        up_q = load_queue_for(execution_id)
        up_m = find_queue_execution(up_q, execution_id)
        if up_m:
            apply_comment_retry_result(up_m["execution"], task_record.get("result") or {}, ended_at)
            up_m["execution"]["first_comment_note"] = None if code == 0 else (task_record.get("result", {}).get("error") or f"Comment retry exited with code {code}")
            up_m["execution"]["logs"] = [
                *execution_logs(up_m["execution"]),
                *[f"[Comment retry] {entry['message']}" for entry in task_record["logs"]],
            ][-500:]
            save_posting_queue(up_q)

    try:
        await stop_profile_container_after_report(profile_id)
    except Exception:
        pass
    return {"success": code == 0, "status": up_m["execution"].get("first_comment_status") if up_m else "failed"}


async def execute_queue_comment_retry(execution_id: str, start_admission_claimed: bool = False):
    return await _run_owned_queue(execution_id, _execute_queue_comment_retry_inner, start_admission_claimed)

async def _delayed_dispatch(delay_ms: int = 100):
    await asyncio.sleep(delay_ms / 1000.0)
    try:
        await dispatch_pending_queue()
    except Exception as err:
        print(f"Delayed dispatch error: {err}")

# Background loops
def recover_preparation_attempt(execution, container_statuses: dict | None = None):
    """Reuse only a matching completed attempt with a live, fenced handoff.

    container_statuses holds statuses read before the queue lock was taken, so
    a slow Docker daemon is never waited on while the lock is held."""
    attempt = execution
    if execution.get('status') == 'ready' and not execution.get('scheduler_lease'):
        attempt = dict(execution, scheduler_lease=execution.get('last_scheduler_lease'))
    if not is_preparation_attempt(attempt) or has_publication_evidence(execution):
        return False
    context = preparation_result_context(attempt)
    result = read_preparation_result(PROFILES_DIR, context)
    completed = bool(result and result.get('status') == 'completed'
                     and result.get('success') is True and not result.get('error'))
    owner = lifecycle.snapshot().get(execution['profile_id']) or {}
    now = time.time()
    reusable = bool(completed and owner.get('state') == 'handoff'
                    and owner.get('token') == context['owner_token']
                    and owner.get('execution_id') == context['execution_id']
                    and owner.get('manager_id') == MANAGER_INSTANCE_ID
                    and min(owner.get('heartbeat_expires_at', 0), owner.get('hard_deadline_at', 0)) > now
                    and ((container_statuses or {}).get(execution['profile_id'])
                         or get_container_status(execution['profile_id'])) == 'running')
    if reusable and execution.get('status') == 'ready':
        return False
    execution['last_active_stage'] = execution.get('stage')
    execution['status'] = execution['stage'] = 'ready' if reusable else 'pending'
    execution['preparation_status'] = 'ready' if reusable else 'pending'
    execution['error'] = None
    execution['ended_at'] = None
    execution['recovered_at'] = datetime.now(timezone.utc).isoformat()
    execution['stage_updated_at'] = execution['recovered_at']
    execution['container_handoff_expires_at'] = (
        datetime.fromtimestamp(owner['heartbeat_expires_at'], tz=timezone.utc).isoformat() if reusable else None
    )
    if completed:
        execution['preparation_telemetry'] = result.get('telemetry')
        execution['preparation_evidence_dir'] = result.get('evidence_dir')
    if reusable:
        execution['preparation_ended_at'] = execution['recovered_at']
    else:
        execution.pop('preparation_ended_at', None)
    execution.setdefault('stage_history', []).append({
        'stage': execution['stage'], 'timestamp': execution['recovered_at'],
        'reason': 'preparation_handoff_recovered' if reusable else 'preparation_retry_required',
        'interrupted_stage': execution['last_active_stage'], 'lease_id': context['lease_id'],
    })
    return True


def _handoff_container_statuses() -> dict:
    """Container status of every account whose prepared browser may be reused.

    Read before the queue lock: while several containers start, each docker
    call can take seconds, and nothing else may read the queue meanwhile.
    """
    try:
        queue = load_recent_queue()
        owners = lifecycle.snapshot()
        live_lease_ids = {l["lease_id"] for l in active_in_memory_scheduler_leases()}
        candidates = [execution for batch in queue.get("daily_batches", [])
                      for post in batch.get("posts", []) for execution in post.get("executions", [])
                      if execution.get("status") == "ready"]
        candidates += find_stale_running_executions(queue, live_lease_ids)
        profile_ids = {execution.get("profile_id") for execution in candidates
                       if (owners.get(execution.get("profile_id")) or {}).get("state") == "handoff"}
        profile_ids.discard(None)
        if not profile_ids:
            return {}
        if len(profile_ids) > 1:
            bulk = get_container_statuses(max_age=0)  # recovery decisions read docker fresh
            if bulk is not None:
                return {pid: bulk.get(pid, "stopped") for pid in profile_ids}
        return {pid: get_container_status(pid) for pid in profile_ids}
    except Exception as err:
        print(f"Could not read container statuses for recovery: {err}")
        return {}


def _publish_intent_exists(execution):
    from backend.config import DATA_DIR

    execution_id = execution.get("execution_id") or ""
    if not re.fullmatch(r"[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,199}", execution_id):
        return False
    directory = "worker/publish-intents" if execution.get("cloud_attempt_id") else "publish-intents"
    return (DATA_DIR / directory / f"{execution_id}.json").is_file()


def recover_stale_queue_executions(reason: str = "expired_scheduler_lease"):
    container_statuses = _handoff_container_statuses()
    # Also runs from the heartbeat thread: keep its read-modify-write atomic.
    with _QUEUE_IO_LOCK:
        _recover_stale_queue_executions_locked(reason, container_statuses)


_full_recovery_done = False


def _recover_stale_queue_executions_locked(reason: str, container_statuses: dict):
    global _full_recovery_done
    try:
        # The first pass after start repairs the whole history; later passes (every
        # 15 s and on each dispatch) only need the recent queue, which holds every
        # unfinished execution.
        queue = load_recent_queue() if _full_recovery_done else load_posting_queue()
        modified = False
        live_lease_ids = {l["lease_id"] for l in active_in_memory_scheduler_leases()}
        live_comment_retries = {
            r["queue_execution_id"] for r in list(active_automation_tasks.values())
            if is_task_process_active(r) and r.get("comment_retry") is True
        }
        checkpointed: dict[str, str] = {}  # profile -> latest run reclassified as a phone checkpoint
        succeeded: dict[str, str] = {}  # profile -> latest run that went fine

        for batch in queue.get("daily_batches", []):
            for post in batch.get("posts", []):
                for execution in post.get("executions", []):
                    if (execution.get("status") in {"pending", "ready"}
                            and not queue_attempt_still_active(execution) and _publish_intent_exists(execution)):
                        execution.update(status="uncertain", stage="publish_clicked",
                                         scheduler_recovery_reason="durable_publish_intent")
                        modified = True
                    if (execution.get('status') in {'uncertain', 'needs_review'}
                            and execution.get('execution_id') not in live_comment_retries
                            and not queue_attempt_still_active(execution)
                            and recover_completed_publication(PROFILES_DIR, execution, post.get('type'))):
                        modified = True
                    if repair_identity_verification_skip(execution):
                        modified = True
                    profile_id, ended_at = execution.get("profile_id"), str(execution.get("ended_at") or "")
                    if repair_phone_checkpoint_skip(execution):
                        modified = True
                        checkpointed[profile_id] = max(checkpointed.get(profile_id, ""), ended_at)
                    elif execution.get("status") in ("completed", "published"):
                        succeeded[profile_id] = max(succeeded.get(profile_id, ""), ended_at)
                    if post.get("type") == "warming" and repair_interrupted_warming(execution):
                        modified = True
                    if execution.get("comment_retry_status") == "running" and execution.get("execution_id") not in live_comment_retries:
                        execution["comment_retry_status"] = "interrupted"
                        execution["comment_retry_ended_at"] = datetime.now(timezone.utc).isoformat()
                        execution["first_comment_status"] = "submission_pending"
                        execution["first_comment_note"] = "Comment-only retry was interrupted; no automatic retry was attempted."
                        modified = True

        for profile_id, at in checkpointed.items():
            # Held as a new checkpoint would be, unless a later run shows the account works again.
            if profile_id and at > succeeded.get(profile_id, ""):
                android_jobs.put_on_hold(profile_id, android_jobs.PHONE_BLOCKED_NOTE)

        for exec_item in find_stale_running_executions(queue, live_lease_ids):
            # A delayed heartbeat is not evidence that the local attempt died.
            # Retain its lease so final stage/result writes remain fenced to it.
            if queue_attempt_still_active(exec_item):
                continue
            stale_lease = exec_item.get("scheduler_lease")
            if _publish_intent_exists(exec_item):
                exec_item["stage"] = "publish_clicked"
            match = find_queue_execution(queue, exec_item.get('execution_id'))
            post_type = match['post'].get('type') if match else None
            if (not recover_completed_publication(PROFILES_DIR, exec_item, post_type)
                    and not recover_preparation_attempt(exec_item, container_statuses)):
                apply_interrupted_execution_recovery(exec_item)
            exec_item["scheduler_recovery_reason"] = reason
            exec_item["last_scheduler_lease"] = stale_lease
            exec_item["scheduler_lease"] = None
            print(f"[Scheduler] Recovered stale execution {exec_item.get('execution_id')} as {exec_item.get('status')} (stage: {exec_item.get('last_active_stage')})")
            modified = True

        # Ready may have been committed just before a manager interruption,
        # after its lease was released but before container ownership handoff.
        for batch in queue.get('daily_batches', []):
            for post in batch.get('posts', []):
                for execution in post.get('executions', []):
                    record = active_automation_tasks.get(execution.get('profile_id'))
                    if (execution.get('status') != 'ready' or execution.get('preparation_status') != 'ready'
                            or (record and record.get('queue_execution_id') == execution.get('execution_id')
                                and is_task_process_active(record))):
                        continue
                    if recover_preparation_attempt(execution, container_statuses):
                        execution['scheduler_recovery_reason'] = 'prepared_session_unavailable'
                        modified = True

        if not modified or save_posting_queue(queue):
            _full_recovery_done = True
    except Exception as err:
        print(f"Error recovering stale queue leases: {err}")


def queue_attempt_still_active(execution: dict) -> bool:
    record = active_automation_tasks.get(execution.get("profile_id"))
    lease_id = (execution.get("scheduler_lease") or {}).get("lease_id")
    # A phone job opens no browser container and its record holds no container owner token: the
    # execution id and lease id fence it. Without this, a late heartbeat made every running phone
    # post look dead, and recovery marked it uncertain while the phone was still posting.
    if (not record or not lease_id
            or record.get("queue_execution_id") != execution.get("execution_id")
            or (record.get("scheduler_lease") or {}).get("lease_id") != lease_id
            or (record.get("surface") != "phone"
                and record.get("container_owner_token") != execution.get("container_owner_token"))):
        return False
    task = _queue_execution_tasks.get(execution.get("execution_id"))
    proc = record.get("process")
    # Keep the attempt fenced while stdout/result draining or termination is
    # pending, including records marked stale before their process has exited.
    return bool((task is not None and not task.done())
                or (proc is not None and proc.returncode is None)
                or is_task_process_active(record))


def heartbeat_scheduler_leases():
    # Runs on the scheduler's thread pool. Holding the queue lock across the
    # read-modify-write stops it from writing back a stale copy over a stage
    # (such as publish_clicked) the event loop saved meanwhile.
    with _QUEUE_IO_LOCK:
        _heartbeat_scheduler_leases_locked()
    recover_stale_queue_executions("scheduler_lease_expired")


def _heartbeat_scheduler_leases_locked():
    now_ms = time.time() * 1000
    queue = None if queue_uses_database() else load_posting_queue()
    queue_modified = False
    scheduler_cfg = get_scheduler_config()

    for record in list(active_automation_tasks.values()):
        if not is_task_process_active(record) or not (record.get("scheduler_lease") or {}).get("lease_id"):
            continue

        token = record.get("container_owner_token")
        if token and not lifecycle.heartbeat(record["profile_id"], token):
            record["status"] = "stale"
            record["error"] = "Absolute automation deadline exceeded or ownership lost"
            proc = record.get("process")
            if proc and proc.returncode is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            continue

        last_act = record.get("last_activity_at") or record.get("started_at") or ""
        try:
            last_act_ms = datetime.fromisoformat(last_act.replace("Z", "+00:00")).timestamp() * 1000
        except Exception:
            last_act_ms = 0.0

        stage = record.get("current_stage") or (record.get("result") or {}).get("current_stage") or "unknown"
        silence_timeout = worker_silence_timeout_ms(stage, scheduler_cfg["lease_ttl_ms"])

        if now_ms - last_act_ms >= silence_timeout:
            record["status"] = "stale"
            record["error"] = f"Live worker exceeded the {round(silence_timeout / 60000)}-minute silence limit in stage '{stage}'"
            proc = record.get("process")
            if proc:
                try:
                    proc.terminate()
                except Exception:
                    pass
            continue

        lease_id = record["scheduler_lease"]["lease_id"]
        q_exec_id = record.get("queue_execution_id")
        if q_exec_id and queue is None:
            lease = heartbeat_queue_execution(q_exec_id, lease_id, scheduler_cfg, now_ms)
            if lease:
                record["scheduler_lease"] = lease
        elif q_exec_id:
            match = find_queue_execution(queue, q_exec_id)
            if match and refresh_execution_lease(match["execution"], lease_id, scheduler_cfg, now_ms):
                record["scheduler_lease"] = dict(match["execution"]["scheduler_lease"])
                queue_modified = True
        elif refresh_execution_lease(record, lease_id, scheduler_cfg, now_ms):
            record["scheduler_lease"] = dict(record["scheduler_lease"])

    if queue_modified:
        save_posting_queue(queue)

_is_dispatching = False


def replan_overdue_posts():
    """Gives overdue Follow active hours items that can't start a fresh planned time."""
    from backend.services import posting_plan

    def replan():
        queue = load_recent_queue()
        moved = posting_plan.replan_overdue(queue, time.time() * 1000)
        if moved:
            save_posting_queue(queue)
            print(f"[Queue Dispatcher] Re-planned {len(moved)} item(s) to keep each account's gap: {', '.join(moved)}")
    try:
        with_queue_claim_lock(replan)
    except RuntimeError:
        pass  # a claim is in progress; the next pass tries again
    except Exception as error:
        print(f"[Queue Dispatcher] Could not re-plan overdue items: {error}")


def _cpu_room(reservations: dict, config: dict) -> bool:
    """Whether one more job (PC or phone) fits under the CPU cap in this dispatcher pass."""
    return reservations.get("cpu_jobs", 0) < config.get("max_cpu_jobs", float("inf"))


def _reserve_dispatch_slot(reservations: dict, kind: str, profile_id: str, config: dict, workload: str = 'post') -> bool:
    """Reserve capacity inside one dispatcher pass before async claims can run."""
    if profile_id in reservations["profiles"]:
        return False
    # Preparing and posting share one pool of job slots.
    if reservations["total"] >= config["max_total_automation_tasks"] or not _cpu_room(reservations, config):
        return False
    key = "publishers" if kind == "publisher" else "preparers"
    work_key = 'live' if workload == 'live' else 'posts'
    work_limit = 'max_live_publishers' if workload == 'live' else 'max_post_publishers'
    if kind == 'publisher' and reservations.get(work_key, 0) >= config.get(work_limit, config['max_publishers']):
        return False
    reservations["profiles"].add(profile_id)
    reservations["total"] += 1
    reservations["cpu_jobs"] = reservations.get("cpu_jobs", 0) + 1
    reservations[key] += 1
    if kind == 'publisher':
        reservations[work_key] = reservations.get(work_key, 0) + 1
    return True


async def _run_dispatched_queue_task(execution_id: str, kind: str):
    """Consume claim races as normal scheduler deferrals instead of orphan errors."""
    if lifecycle.UPDATE_MAINTENANCE:
        return {"success": False, "status": "deferred", "error": "App update maintenance"}
    try:
        if kind == "preparer":
            match = find_queue_execution(load_queue_for(execution_id), execution_id)
            if not match:
                raise RuntimeError("Execution not found")
            if match["post"].get("type") != "warming":
                return await execute_queue_preparation(execution_id)
        return await execute_queue_item(execution_id, kind)
    except Exception as err:
        message = str(err)
        expected_prefixes = (
            "App update maintenance",
            "Batch iteration is not ready:",
            "Scheduler could not claim execution:",
            "Execution is not ready for the publisher slot",
            "Execution does not require passive preparation",
            "Execution not found",
            "queue_claim_in_progress",
            "Container cleanup is in progress",
            "Network recovery is not ready for dispatch",
            "Proxy measurement is in progress",
            "Execution was cancelled",
            "Account is on hold",
        )
        if isinstance(err, RuntimeError) and message.startswith(expected_prefixes):
            print(f"[Queue Dispatcher] Deferred {execution_id}: {message}")
            return {"success": False, "status": "deferred", "error": message}
        print(f"[Queue Dispatcher] Execution task {execution_id} failed: {message}")
        traceback.print_exc()
        return {"success": False, "status": "scheduler_error", "error": message}


async def dispatch_pending_queue():
    global _is_dispatching
    if _is_dispatching or lifecycle.UPDATE_MAINTENANCE:
        return
    _is_dispatching = True
    try:
        await asyncio.to_thread(recover_stale_queue_executions, "dispatcher_stale_lease")
        await asyncio.to_thread(replan_overdue_posts)
        scheduler_cfg = get_scheduler_config()
        queue_snapshot = await asyncio.to_thread(load_recent_queue)
        try:
            # Jobs left only on a phone that stayed disconnected end with their batch (phone_offline_skip).
            if await asyncio.to_thread(phone_offline_skip.skip_jobs_on_disconnected_phones, queue_snapshot):
                queue_snapshot = await asyncio.to_thread(load_recent_queue)
        except Exception as err:  # never stops the pass; tried again on the next one
            print(f"[Queue Dispatcher] Could not skip jobs on disconnected phones: {err}")
        # Auto warming visits always come after every post that is due, and a
        # prepared account posts before another account starts preparing.
        due_executions = sorted(ordered_due_executions(queue_snapshot, time.time() * 1000),
                                key=lambda execution: (bool(execution.get("auto_warming")),
                                                       execution.get("status") != "ready"))

        initial_slots = scheduler_snapshot(
            queue_snapshot,
            active_in_memory_scheduler_leases(),
            scheduler_cfg,
        )["active"]
        reservations = {
            "profiles": set(),
            "publishers": initial_slots["publishers"],
            "preparers": initial_slots["preparers"],
            "total": initial_slots["total"],
            'posts': initial_slots.get('posts', initial_slots['publishers']),
            'live': initial_slots.get('live', 0),
            # Preparations started in this pass, before the queue shows them.
            'new_preparations': 0,
            # PC and phone jobs together, against the CPU cap.
            'cpu_jobs': initial_slots["total"] + initial_slots.get("phones", 0),
        }

        from backend.services import auto_warming
        # Phone comment follow-ups first: they finish posts that already went out.
        busy_profiles = {pid for pid, record in active_automation_tasks.items() if is_task_process_active(record)}
        await android_jobs.dispatch_comments_off_loop(busy_profiles)
        # Then upload rechecks: unconfirmed reels whose upload Facebook may still send on its next start.
        await android_jobs.dispatch_rechecks_off_loop(busy_profiles)
        cooldown_retry_ms = None
        # Once a post could not start in this pass, no auto visit may take a slot.
        post_waiting = False
        # One read of the queue serves the pass until this pass claims something. Reading it again for
        # every candidate made a pass with dozens of jobs waiting for a phone take minutes, and PC posts
        # behind them waited that long for free slots. The claim re-reads the queue under its own lock
        # and checks the item again, so a slightly older snapshot never starts anything twice.
        current_q = queue_snapshot
        queue_stale = False
        # Phones found busy in this pass, and those whose running visit was already asked to yield.
        busy_phones: set = set()
        yielded_phones: set = set()

        async def make_room(post_match):
            nonlocal post_waiting
            post_waiting = True
            await asyncio.to_thread(lambda: auto_warming.yield_for_post(load_recent_queue(), post_match["execution"]))

        for execution in due_executions:
            # A queue can contain many due profiles. Let browser results,
            # heartbeats, timeouts and HTTP requests run between candidates.
            await asyncio.sleep(0)
            exec_id = execution["execution_id"]
            if queue_stale:
                # Read-only snapshot: parsing a multi-MB queue must not stall the event loop.
                current_q = await asyncio.to_thread(load_recent_queue)
                queue_stale = False
            match = find_queue_execution(current_q, exec_id)
            if not match or match["execution"].get("status") not in ("pending", "ready"):
                continue
            if not cloud_execution_allowed(match["execution"]):
                continue
            if match["execution"].get("container_cleanup_in_progress"):
                continue
            from backend.services.queue_network_recovery import proxy_measurement_active
            if proxy_measurement_active(current_q, match["execution"], time.time()):
                continue

            pid = match["execution"]["profile_id"]
            standalone_warming = match["post"].get("type") == "warming"
            auto_visit = auto_warming.is_auto_batch(match["batch"])
            # A visit not yet started waits for its device's switch; a running one is never stopped here.
            if auto_visit and (post_waiting or not auto_warming.enabled_for_profile(pid)):
                continue
            prep_mode = match["execution"].get("preparation_mode") or "off"
            needs_prep = (
                not standalone_warming
                and match["execution"].get("status") == "pending"
                and prep_mode != "off"
                and match["execution"].get("preparation_status") == "pending"
            )

            iteration_check = batch_iteration_availability(
                match["batch"],
                target_execution=match["execution"],
            )
            if not iteration_check["allowed"]:
                retry_after_ms = iteration_check.get("retry_after_ms")
                if retry_after_ms is not None:
                    cooldown_retry_ms = (
                        retry_after_ms
                        if cooldown_retry_ms is None
                        else min(cooldown_retry_ms, retry_after_ms)
                    )
                continue

            phone = android_jobs.phone_of(pid)
            if phone:
                # A phone has no container; it runs one job at a time across its accounts.
                serial = phone.get("device_serial")
                if (serial in busy_phones or android_jobs.phone_busy(serial)
                        or serial in reservations.setdefault("phones", set())):
                    busy_phones.add(serial)
                    # Asking the phone's running visit to yield once per pass is enough for all its posts.
                    if not auto_visit and serial not in yielded_phones:
                        yielded_phones.add(serial)
                        await asyncio.to_thread(lambda: auto_warming.yield_phone_for_post(load_recent_queue(), serial))
                    continue
                # Off the event loop: a root check asks the phone over adb, which stalled every
                # request once a few phones were connected.
                if await asyncio.to_thread(android_devices.phone_rooted, serial):
                    # No post or warming while ADB runs as root: it waits, unclaimed, until root is off.
                    continue
                if await asyncio.to_thread(android_devices.phone_offline, serial):
                    # An unplugged phone: its jobs wait, unclaimed, until ADB sees it again.
                    continue
                if android_devices.phone_starting(serial):
                    # A phone that just restarted: the next claim after the cached answer asks it again.
                    continue
                phone_slot = "preparer" if standalone_warming else "publisher"
                # A phone job takes none of this PC's slots: only its account being busy holds it back.
                if (pid in reservations["profiles"] or not _cpu_room(reservations, scheduler_cfg)
                        or not can_acquire_scheduler_slot(
                            current_q, active_in_memory_scheduler_leases(), phone_slot, pid, scheduler_cfg,
                            device="phone")["allowed"]):
                    continue
                reservations["profiles"].add(pid)
                reservations["phones"].add(serial)
                reservations["cpu_jobs"] = reservations.get("cpu_jobs", 0) + 1
                print(f"[Queue Dispatcher] Claiming phone slot for {exec_id} on profile {pid}...")
                asyncio.create_task(_run_dispatched_queue_task(exec_id, phone_slot))
                queue_stale = True
                continue

            if needs_prep and not preparation_has_room(
                count_buffered_preparations(current_q, exec_id) + reservations['new_preparations'],
                reservations['posts'], scheduler_cfg,
            ):
                continue

            container_running = await asyncio.to_thread(get_container_status, pid) == 'running'
            if not container_running and await asyncio.to_thread(count_running_profile_containers) >= scheduler_cfg["max_active_profile_containers"]:
                if not auto_visit:
                    await make_room(match)
                continue

            slot_kind = "preparer" if (needs_prep or standalone_warming) else "publisher"
            workload = 'live' if match['post'].get('type') == 'live' else 'post'
            availability = can_acquire_scheduler_slot(
                current_q, active_in_memory_scheduler_leases(), slot_kind, pid, scheduler_cfg, workload=workload
            )
            if not availability["allowed"]:
                if not auto_visit:
                    await make_room(match)
                continue

            if not _reserve_dispatch_slot(reservations, slot_kind, pid, scheduler_cfg, workload=workload):
                if not auto_visit:
                    await make_room(match)
                continue

            if not container_running:
                admission = await asyncio.to_thread(claim_container_start_admission)
                if not admission["allowed"]:
                    reservations["profiles"].discard(pid)
                    reservations["total"] -= 1
                    reservations["cpu_jobs"] -= 1
                    reservations["publishers" if slot_kind == "publisher" else "preparers"] -= 1
                    if slot_kind == 'publisher':
                        reservations['live' if workload == 'live' else 'posts'] -= 1
                    if admission.get("reason") == "container_start_spacing":
                        from backend.services.adaptive_runtime import current_start_spacing_ms
                        spacing_ms = current_start_spacing_ms()
                        cooldown_retry_ms = (spacing_ms if cooldown_retry_ms is None
                                             else min(cooldown_retry_ms, spacing_ms))
                    continue

            if needs_prep:
                reservations['new_preparations'] += 1
            print(f"[Queue Dispatcher] Claiming {slot_kind} slot for {exec_id} on profile {pid}...")
            asyncio.create_task(_run_dispatched_queue_task(exec_id, slot_kind))
            queue_stale = True
        if cooldown_retry_ms is not None:
            asyncio.create_task(_delayed_dispatch(cooldown_retry_ms + 100))
    except Exception as err:
        print(f"Queue Dispatcher error: {err}")
    finally:
        _is_dispatching = False
