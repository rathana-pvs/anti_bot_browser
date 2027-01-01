"""Queue jobs for phone accounts: photo and reel posts, their first comment, and warming visits.

A phone shows one Android user at a time, so a phone runs one job at a time, whichever of its accounts
it is for. A job opens the account the same way the app does (switch to its user, stop the others,
verify its proxy), keeps the phone held, and runs ``automation/phone_runner.py``.

The first comment is a follow-up, not part of the post job: the post job ends as published with the
comment ``phone_pending``, and the dispatcher starts the comment when the phone is free. That state is
in the queue file, so a restart picks it up again. A comment interrupted while running is never sent
again automatically.

An unconfirmed reel whose upload Facebook may still hold (its bar was up when the job gave up) gets an
upload recheck the same way: when the phone is free, the account is opened, Facebook started afresh, and
the reel looked for on the profile. It sends nothing, so a found reel becomes published and anything else
leaves the post unconfirmed for the person, as before.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path

from automation.warming_options import normalize_warming_options
from backend.config import AUTOMATION_PYTHON, AUTOMATION_RUNNER, PROFILES_DIR, ROOT_DIR, SHARED_MEDIA_DIR
from backend.services import account_hold, android_devices, android_live, android_network
from backend.services.android_devices import ANDROID_RUNTIME, read_profile_runtime
from backend.services.queue_safety import PHONE_CHECKPOINT_ERROR as PHONE_BLOCKED_ERROR, apply_warming_result
from backend.services.queue_scheduler import release_execution_lease
from backend.services.queue_service import (_QUEUE_IO_LOCK, execution_logs, find_queue_execution, load_posting_queue,
                                            load_queue_for, load_recent_queue,
                                            persist_queue_execution_stage, save_posting_queue)
from backend.stores import accounts as account_store

PHONE_RUNNER = AUTOMATION_RUNNER.with_name("phone_runner.py")
IMAGE_TYPES = (".jpg", ".jpeg", ".png")
VIDEO_TYPES = (".mp4",)
COMMENT_PENDING, COMMENT_RUNNING = "phone_pending", "phone_commenting"

MAX_COMMENT_STARTS = 5
_comments_running: set[str] = set()

RECHECK_PENDING, RECHECK_RUNNING = "pending", "running"
# Starts of an upload recheck whose account was not ready, or that was interrupted, before it gives up.
MAX_RECHECK_STARTS = 3
RECHECK_RETRY_S = 120
_rechecks_running: set[str] = set()
RECHECK_NOTES = {
    "not_found": "Upload recheck: Facebook was started again, but the reel did not show on the Page",
    "still_uploading": "Upload recheck: Facebook still showed its upload bar after it was started again",
    "upload_error": "Upload recheck: Facebook shows an upload error for the reel; its Try again was left to you",
    "superseded": "Upload recheck skipped: the account has posted since, so the Page cannot tell the posts apart",
    "not_started": "Upload recheck: the phone account could not be opened",
}

# Per-account cooldown so the same account doesn't post on a metronome. Keyed by profile_id, holds
# the monotonic time the last post finished. Only published / uncertain outcomes record a cooldown;
# failed-before-publish does not, so retries aren't throttled. In-memory is fine — a restart takes
# longer than the cooldown anyway.
POST_COOLDOWN_FLOOR_S = 60.0
POST_COOLDOWN_MEAN_EXTRA_S = 60.0
POST_COOLDOWN_CEILING_S = 240.0
_last_post_at: dict[str, float] = {}


def _post_cooldown_seconds() -> float:
    """A 60 s floor plus an exponential tail with mean 60 s, clamped at 240 s: most gaps 60–180 s,
    the occasional longer break — not a flat uniform."""
    extra = min(POST_COOLDOWN_CEILING_S - POST_COOLDOWN_FLOOR_S,
                random.expovariate(1 / POST_COOLDOWN_MEAN_EXTRA_S))
    return POST_COOLDOWN_FLOOR_S + extra


async def _wait_post_cooldown(profile_id: str) -> None:
    last = _last_post_at.get(profile_id)
    if last is None:
        return
    needed = _post_cooldown_seconds()
    waited = time.monotonic() - last
    remaining = needed - waited
    if remaining > 0:
        await asyncio.sleep(remaining)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def phone_of(profile_id: str) -> dict | None:
    """The account's phone runtime (serial and Android user), or None for a PC account."""
    runtime = read_profile_runtime(profile_id) if profile_id else None
    return runtime if runtime and runtime.get("kind") == ANDROID_RUNTIME else None


def phone_busy(serial: str) -> bool:
    return android_devices.job_on(serial) is not None


def _wait_message(serial: str) -> str:
    """Why a post or warming did not get the phone; it stays pending and starts once the phone is free."""
    if android_devices.phone_offline(serial):
        return android_devices.OFFLINE_MESSAGE
    if android_devices.phone_rooted(serial):
        return "ADB on the phone runs as root; the job waits until root is turned off"
    if android_devices.phone_starting(serial):
        return android_devices.STARTING_MESSAGE
    return "The phone is running another job"


def accepts_automation(config: dict) -> bool:
    """Phone accounts are created with automation marked unavailable; posting from the phone now
    works, so that marker alone no longer keeps them out of the queue."""
    automation = config.get("automation") or {}
    return ((config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME
            and automation.get("reason") == android_devices.AUTOMATION_UNAVAILABLE)


def can_take_auto_visit(config: dict) -> bool:
    """Auto warming only uses a phone that is set up, here, this PC's to run and idle: nobody is
    watching it in the app, since a visit switches the Android user on screen."""
    from backend.services.android_setup import is_set_up
    runtime = config.get("runtime") or {}
    serial = android_devices.canonical_serial(runtime.get("device_serial"))
    if not serial or not is_set_up(config) or phone_busy(serial) or serial in android_live._sessions:
        return False
    if android_devices.phone_rooted(serial):  # no Android user is used while ADB runs as root
        return False
    if (android_devices.load_store()["devices"].get(serial) or {}).get("role") == "secondary":
        return False
    # The shared phone list, not a listing of its own that asks every phone for its serial.
    return android_devices.phone_connected_now(serial) is True


def media_path(post: dict) -> Path | None:
    name = post.get("media_file") or ""
    if not name:
        return None
    path = (SHARED_MEDIA_DIR / name).resolve()
    return path if path.parent == SHARED_MEDIA_DIR.resolve() else None


def unsupported_reason(post: dict) -> str | None:
    kind = post.get("type") or "photo"
    if kind == "warming":
        if (post.get("warming_options") or {}).get("check"):
            return "Account checks are not available on phones yet."
        return None
    if kind not in ("photo", "post", "reel"):
        return f"{kind.capitalize()} jobs are not available on phones yet."
    path = media_path(post)
    if not path or not path.is_file():
        return "Phone posts need a photo or video from the media library."
    if kind == "reel" and path.suffix.lower() not in VIDEO_TYPES:
        return "Phone reels need an MP4 video."
    if kind != "reel" and path.suffix.lower() not in IMAGE_TYPES:
        return "Phone photo posts need a JPEG or PNG image."
    return None


def _update(execution_id: str, lease_id: str | None, change) -> dict | None:
    """Applies `change` to the execution when this attempt still owns it; returns the execution.
    Read and saved under the queue lock, so a change saved meanwhile (a pause, an edit) is kept."""
    with _QUEUE_IO_LOCK:
        return _update_locked(execution_id, lease_id, change)


def _update_locked(execution_id: str, lease_id: str | None, change) -> dict | None:
    queue = load_queue_for(execution_id)
    match = find_queue_execution(queue, execution_id)
    if not match:
        return None
    if lease_id and (match["execution"].get("scheduler_lease") or {}).get("lease_id") != lease_id:
        return None
    change(match["execution"])
    if lease_id:
        release_execution_lease(match["execution"], lease_id)
    save_posting_queue(queue)
    return match["execution"]


PHONE_BLOCKED_NOTE = "Facebook logged out or stopped this account on the phone"
IDENTITY_HOLD_NOTE = "Facebook asks this account to confirm its identity on the phone"
LOGGED_OUT_HOLD_NOTE = "Facebook is logged out on the phone: log this account in again"
IDENTITY_AFTER_TAP_ERROR = ("Facebook asks this account to confirm its identity. It came up after Share now, so check the "
                            "Page for the post before posting it again; then confirm the identity in the Facebook app "
                            "on the phone.")
IDENTITY_VERIFICATION = "identity_verification_required"  # the runner's `account_block`, as ACCOUNT_BLOCK_ERRORS names it


def hold_blocked(profile_id: str, result: dict) -> dict:
    """Holds a stopped account with a note that says why; returns the fields that mark the job with it, which
    account health reads (an identity check shows as identity verification, never as a logout)."""
    block = result.get("account_block")
    put_on_hold(profile_id, {IDENTITY_VERIFICATION: IDENTITY_HOLD_NOTE, "logged_out": LOGGED_OUT_HOLD_NOTE}.get(block,
                                                                                                          PHONE_BLOCKED_NOTE))
    return {"account_block": block} if block in (IDENTITY_VERIFICATION, "logged_out") else {}


def put_on_hold(profile_id: str, note: str) -> None:
    profile_dir = PROFILES_DIR / profile_id
    try:
        config = account_store.read(profile_dir)
    except (OSError, ValueError):
        return
    if account_hold.on_hold(config):  # an existing hold keeps its own note and start
        return
    account_hold.hold(config, note, datetime.now(timezone.utc))
    account_store.write(profile_dir, config)


def _note_companion(record: dict, opened: dict) -> None:
    """The companion app update tried while the account opened, in the job's log."""
    from backend.services.automation_service import normalize_stored_log

    companion = opened.get("companion") or {}
    if companion.get("updated"):
        line = f"event=companion_app action=updated from={companion.get('from')} to={companion.get('to')}"
    elif companion.get("error"):
        line = f"event=companion_app action=update_failed to={companion.get('to')} reason={companion['error']}"
    elif companion.get("waiting"):
        line = f"event=companion_app action=update_later reason={companion['waiting']}"
    else:
        return
    record["logs"].append(normalize_stored_log(line, record["profile_id"]))


def _back_to_pending(ex: dict) -> None:
    ex.update(status="pending", stage="pending", automation_container_owned=False)


def _blocked_error(result: dict) -> str:
    if result.get("account_block") == "logged_out" and result.get("reason"):
        return str(result["reason"])[:400]  # its own words: what Facebook shows, and what to do
    if result.get("account_block") == IDENTITY_VERIFICATION:
        from backend.services.account_health import IDENTITY_VERIFICATION_ERROR
        return IDENTITY_VERIFICATION_ERROR
    reason = result.get("reason")
    return f"{PHONE_BLOCKED_ERROR}: {reason}"[:400] if reason else PHONE_BLOCKED_ERROR


async def _run_runner(args: list[str], record: dict, on_event, hold: tuple[str, str] | None = None) -> dict:
    """Runs the phone runner, feeding each event to `on_event`; returns its last-line result. `hold`
    (serial, holder) records the runner on the phone's reservation, so a restart keeps the phone
    reserved while the runner outlives the backend."""
    from backend.services.automation_service import automation_worker_env, normalize_stored_log
    proc = await asyncio.create_subprocess_exec(
        str(AUTOMATION_PYTHON), "-u", str(PHONE_RUNNER), *args, cwd=str(ROOT_DIR), env=automation_worker_env(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    record["process"] = proc
    record["lifecycle_active"] = False
    if hold:
        android_devices.attach_job_process(*hold, proc.pid)
    result: dict = {}
    async for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        record["last_activity_at"] = now_iso()
        parsed = None
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
            except ValueError:
                pass
        if isinstance(parsed, dict) and "event" in parsed:
            on_event(parsed)
            line = " ".join(f"{key}={value}" for key, value in parsed.items() if key != "t")
        elif isinstance(parsed, dict) and "status" in parsed:
            result = parsed
            continue
        elif "Warning" in line or line.startswith(("warnings.warn", "\x1b[")):
            continue  # OCR start-up noise
        record["logs"].append(normalize_stored_log(line, record["profile_id"]))
    record["exit_code"] = await proc.wait()
    record["process"] = None
    return result


# --- post jobs -------------------------------------------------------------------------------------

_COMMENT_STATUS = {"posted": "submitted_verified", "uncertain": "submitted_unverified",
                   "skipped": "failed_input_not_found", "not_started": COMMENT_PENDING}


def _comment_status(comment: str | None, sent: bool) -> str:
    """The queue's first comment state for a runner's `comment` outcome. With no known outcome (the
    runner died, or the account was stopped) a comment whose send tap happened may have gone out."""
    status = _COMMENT_STATUS.get(comment)
    if status is None:
        status = "submitted_unverified" if sent else "failed_input_not_found"
    return status


def _comment_fields(result: dict, sent: bool) -> dict:
    """Queue fields for the first comment written in the post's own job. A comment the job could not
    start ("pending") is due now as a follow-up, before the phone goes to another account's post."""
    comment = result.get("comment")
    if comment in (None, "not_requested"):
        return {}
    if comment == "pending":
        return {"first_comment_status": COMMENT_PENDING, "phone_comment_due_at": datetime.now(timezone.utc).isoformat(),
                "first_comment_note": result.get("comment_reason")}
    status = _comment_status(comment, sent)
    fields = {"first_comment_status": status, "first_comment_note": result.get("comment_reason")}
    if status == "submitted_verified":
        fields["first_comment_verified_at"] = now_iso()
    return fields


async def execute_queue_phone(claim_res: dict) -> dict:
    """Runs one claimed photo or reel execution on its phone. Called with the account's queue lease
    and lifecycle ownership already held."""
    from backend.services.automation_service import _delayed_dispatch, active_automation_tasks
    execution, post = claim_res["targetExec"], claim_res["targetPost"]
    if post.get("type") == "warming":
        return await execute_queue_warming(claim_res)
    execution_id, lease_id = execution["execution_id"], claim_res["leaseId"]
    profile_id = execution["profile_id"]
    runtime = phone_of(profile_id) or {}
    serial, user_id = runtime.get("device_serial"), runtime.get("android_user_id")

    def finish(status: str, error: str | None, **fields) -> dict:
        def change(ex):
            ex.update(status=status, error=error, ended_at=now_iso(), automation_container_owned=False, **fields)
            if status == "failed_before_publish":
                ex["retry_count"] = (ex.get("retry_count") or 0) + 1
            if status not in ("uncertain",):
                ex["stage"] = fields.get("stage") or status
        _update(execution_id, lease_id, change)
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": status == "published", "status": status}

    reason = unsupported_reason(post) or android_devices.detached_reason(runtime)
    if reason or not serial:
        return finish("skipped_unsupported", reason or "The account's phone is not known.")
    # Space posts for the same account; the phone stays free for other accounts during the wait.
    await _wait_post_cooldown(profile_id)
    holder = f"post:{execution_id}"
    # Off the event loop: reserving asks the phone over adb whether ADB runs as root.
    if not await asyncio.to_thread(android_devices.hold_for_job, serial, holder, profile_id):
        def back_to_pending(ex):
            ex.update(status="pending", stage="pending", automation_container_owned=False)
        _update(execution_id, lease_id, back_to_pending)
        return {"success": False, "status": "deferred", "error": await asyncio.to_thread(_wait_message, serial)}

    kind = "reel" if post.get("type") == "reel" else "photo"
    post_comment = execution.get("first_comment", post.get("first_comment")) or ""
    record = {"profile_id": profile_id, "task": kind, "status": "running", "started_at": now_iso(),
              "ended_at": None, "logs": [], "result": None, "current_stage": "opening", "error": None,
              "queue_execution_id": execution_id, "scheduler_lease": claim_res["lease"], "process": None,
              # Active while the account opens (up to a few minutes of proxy checks), before the runner exists.
              "last_activity_at": now_iso(), "lifecycle_active": True, "surface": "phone"}
    active_automation_tasks[profile_id] = record
    tapped_at: list[str] = []
    published_seen = comment_sent = False

    def on_event(event: dict) -> None:
        nonlocal published_seen, comment_sent
        name = event.get("event")
        if name == "about_to_publish":
            # Durable before the tap result is known: from here a failure is never retried.
            tapped_at.append(now_iso())
            record["current_stage"] = "publish_clicked"
            persist_queue_execution_stage(execution_id, "publish_clicked", tapped_at[0], lease_id)
        elif name == "published":
            published_seen = True
            record["current_stage"] = "commenting" if post_comment else "verifying"
        elif name == "about_to_comment":
            comment_sent = True

    try:
        opened = await asyncio.to_thread(android_network.open_account, profile_id, True)
        _note_companion(record, opened)
        if not opened["ready"] and opened.get("travelling"):
            # The proxy's exit moved to another timezone: the account now travels, and the queue holds the item
            # until it arrives (account_hold.admits). Nothing ran, so it waits instead of failing.
            record["status"] = "waiting"
            _update(execution_id, lease_id, _back_to_pending)
            return {"success": False, "status": "deferred", "error": opened.get("reason")}
        if not opened["ready"]:
            record["status"] = "failed"
            return finish("failed_before_publish", f"The phone account is not ready: {opened.get('reason')}")
        evidence = PROFILES_DIR / profile_id / "automation_evidence" / execution_id
        args = ["--serial", serial, "--user", str(user_id), "--task", kind, "--media", str(media_path(post)),
                "--caption", execution.get("spun_caption") or post.get("base_caption") or "",
                # The first comment runs in this job, once the post is confirmed and found on the profile:
                # each account finishes its whole task before the phone goes to another account.
                "--comment", post_comment, "--evidence-dir", str(evidence)]
        record["current_stage"] = "running"
        result = await _run_runner(args, record, on_event, (serial, holder))
        record["result"] = result
        outcome = result.get("status")
        common = {"logs": [entry["message"] for entry in record["logs"]][-500:], "evidence_dir": str(evidence)}
        if outcome != "published" and published_seen:
            # The runner stopped after the post was confirmed, during its comment: the post stands.
            result = {**result, "comment": "uncertain" if comment_sent else "pending",
                      "comment_reason": result.get("reason") or "The phone job stopped during the first comment"}
            outcome = "published"
        if outcome == "published":
            record["status"] = "completed"
            if result.get("account_blocked"):
                common.update(hold_blocked(profile_id, result))
            return finish("published", None, published_at=now_iso(), stage="published",
                          publish_tapped_at=tapped_at[0] if tapped_at else None,
                          **_comment_fields(result, comment_sent), **common)
        if result.get("account_block") == IDENTITY_VERIFICATION and outcome in ("blocked", "uncertain"):
            # Facebook asks the account to confirm its identity, before or after the publish tap (Caroline
            # Thompson, December 2026: during the reel's upload). An error that says so, not "uncertain": the queue
            # never runs skipped_auth_required again, so nothing is posted twice, and the tap stays on record.
            common.update(hold_blocked(profile_id, result))
            record["status"] = "skipped_auth_required"
            return finish("skipped_auth_required", IDENTITY_AFTER_TAP_ERROR if tapped_at else _blocked_error(result),
                          publish_tapped_at=tapped_at[0] if tapped_at else None,
                          media_left_on_phone=result.get("media_left"), **common)
        if outcome == "blocked":
            # Attention and on hold. A post whose publish tap happened stays for review, never skipped.
            common.update(hold_blocked(profile_id, result))
            if tapped_at:
                record["status"] = "needs_review"
                return finish("needs_review", result.get("reason"), **common)
            record["status"] = "skipped_auth_required"
            return finish("skipped_auth_required", _blocked_error(result), **common)
        if outcome == "uncertain" or tapped_at:
            if result.get("account_blocked"):  # a checkpoint after the tap: held, and the post left for review
                common.update(hold_blocked(profile_id, result))
            record["status"] = "uncertain"
            if kind == "reel" and result.get("upload_pending") and tapped_at:
                # Facebook may still send it on its next start: the recheck opens the account again soon.
                common.update(phone_recheck_status=RECHECK_PENDING, phone_recheck_due_at=now_iso())
            return finish("uncertain", result.get("reason") or "The phone job stopped after the publish tap",
                          media_left_on_phone=result.get("media_left"),
                          publish_tapped_at=tapped_at[0] if tapped_at else None, **common)
        if outcome == "skipped_personal_profile":
            # Facebook was on the person, not a Page: nothing was composed, and a retry would find the same.
            record["status"] = "skipped"
            return finish("skipped_personal_profile", result.get("reason"), **common)
        record["status"] = "failed"
        return finish("failed_before_publish", result.get("reason") or
                      f"The phone runner exited with code {record.get('exit_code')}", **common)
    except Exception as error:
        record["status"] = "uncertain" if tapped_at else "failed"
        return finish("uncertain" if tapped_at else "failed_before_publish", f"{type(error).__name__}: {error}")
    finally:
        record["ended_at"] = now_iso()
        record["scheduler_lease"] = None
        record["lifecycle_active"] = False
        android_devices.release_job(serial, holder)
        if record.get("status") in ("completed", "uncertain"):
            _last_post_at[profile_id] = time.monotonic()


# --- warming visits --------------------------------------------------------------------------------

async def execute_queue_warming(claim_res: dict) -> dict:
    """Runs one claimed warming item on its phone: browsing only, nothing published, so a stopped
    visit is simply failed and leaves no post cooldown behind."""
    from backend.services.automation_service import _delayed_dispatch, active_automation_tasks, normalize_stored_log
    execution, post = claim_res["targetExec"], claim_res["targetPost"]
    execution_id, lease_id = execution["execution_id"], claim_res["leaseId"]
    profile_id = execution["profile_id"]
    runtime = phone_of(profile_id) or {}
    serial, user_id = runtime.get("device_serial"), runtime.get("android_user_id")
    options = normalize_warming_options(post.get("warming_options"))
    fill_page = options["page_info"]
    add_email = options["add_email"] and not fill_page
    create_page = options["create_page"] and not fill_page and not add_email
    switch_page = options["switch_page"] and not fill_page and not add_email and not create_page
    check_followers = options["check_followers"] and not (fill_page or add_email or create_page or switch_page)
    task = ("page_info" if fill_page else "email" if add_email else "page_create" if create_page
            else "page_switch" if switch_page else "followers_check" if check_followers else "warming")
    # Create Page is not idempotent: once its runner started, a run with no result may have made the Page.
    runner = {"started": False}

    def finish(status: str, error: str | None, result: dict | None = None, **fields) -> dict:
        def change(ex):
            ex.update(status=status, stage=status, error=error, ended_at=now_iso(), automation_container_owned=False, **fields)
            if status == "completed":
                apply_warming_result(ex, result)
        _update(execution_id, lease_id, change)
        if status == "completed" and result is not None:
            from backend.services import facebook_page
            facebook_page.record_from_result(profile_id, result, execution_id)
        if fill_page:
            from backend.services import page_info
            page_info.record_result(profile_id, execution_id, status, result, error)
        if add_email:
            from backend.services import email_update
            email_update.record_result(profile_id, execution_id, status, result, error)
        if create_page:
            from backend.services import page_create
            page_create.record_result(profile_id, execution_id, status, result, error, runner_started=runner["started"])
        asyncio.create_task(_delayed_dispatch(100))
        return {"success": status == "completed", "status": status}

    reason = unsupported_reason(post) or android_devices.detached_reason(runtime)
    if reason or not serial:
        return finish("skipped_unsupported", reason or "The account's phone is not known.")
    holder = f"{task}:{execution_id}"
    # Off the event loop: reserving asks the phone over adb whether ADB runs as root.
    if not await asyncio.to_thread(android_devices.hold_for_job, serial, holder, profile_id):
        def back_to_pending(ex):
            ex.update(status="pending", stage="pending", automation_container_owned=False)
        _update(execution_id, lease_id, back_to_pending)
        return {"success": False, "status": "deferred", "error": await asyncio.to_thread(_wait_message, serial)}

    record = {"profile_id": profile_id, "task": task, "status": "running", "started_at": now_iso(),
              "ended_at": None, "logs": [], "result": None, "current_stage": "opening", "error": None,
              "queue_execution_id": execution_id, "scheduler_lease": claim_res["lease"], "process": None,
              "last_activity_at": now_iso(), "lifecycle_active": True, "surface": "phone"}
    active_automation_tasks[profile_id] = record
    try:
        if fill_page:
            from backend.services import page_info
            try:
                plan_file = page_info.runner_plan_file(profile_id, execution_id)
            except page_info.AlreadyFilled as complete:
                message = str(complete)
                record.update(status="completed", current_stage="completed",
                              logs=[normalize_stored_log(message, profile_id)])
                return finish("completed", None, logs=[message])
            except ValueError as missing:
                record["status"] = "failed"
                return finish("failed_before_publish", str(missing))
        opened = await asyncio.to_thread(android_network.open_account, profile_id, True)
        _note_companion(record, opened)
        if not opened["ready"] and opened.get("travelling"):
            # The proxy's exit moved to another timezone: the account now travels, and the queue holds the item
            # until it arrives (account_hold.admits). Nothing ran, so it waits instead of failing.
            record["status"] = "waiting"
            _update(execution_id, lease_id, _back_to_pending)
            return {"success": False, "status": "deferred", "error": opened.get("reason")}
        if not opened["ready"]:
            record["status"] = "failed"
            return finish("failed_before_publish", f"The phone account is not ready: {opened.get('reason')}")
        evidence = PROFILES_DIR / profile_id / "automation_evidence" / execution_id
        if fill_page:
            args = ["--serial", serial, "--user", str(user_id), "--task", "page_info", "--plan", str(plan_file),
                    "--evidence-dir", str(evidence)]
        elif add_email:
            from backend.services import email_update
            try:
                run_file = email_update.runner_file(profile_id, execution_id)
            except ValueError as missing:
                record["status"] = "failed"
                return finish("failed_before_publish", str(missing))
            args = ["--serial", serial, "--user", str(user_id), "--task", "add_email", "--plan", str(run_file),
                    "--evidence-dir", str(evidence)]
        elif create_page:
            from backend.services import page_create
            try:
                run_file = page_create.runner_file(profile_id, execution_id)
            except ValueError as missing:
                record["status"] = "failed"
                return finish("failed_before_publish", str(missing))
            args = ["--serial", serial, "--user", str(user_id), "--task", "create_page", "--plan", str(run_file),
                    "--evidence-dir", str(evidence)]
        elif switch_page:
            args = ["--serial", serial, "--user", str(user_id), "--task", "switch_page", "--evidence-dir", str(evidence)]
        elif check_followers:
            args = ["--serial", serial, "--user", str(user_id), "--task", "check_followers", "--evidence-dir", str(evidence)]
        else:
            args = ["--serial", serial, "--user", str(user_id), "--task", "warming", "--profile", profile_id,
                    "--warming-options", json.dumps(options), "--evidence-dir", str(evidence)]
        record["current_stage"] = "warming"
        runner["started"] = True
        result = await _run_runner(args, record, lambda event: None, (serial, holder))
        record["result"] = result
        common = {"logs": [entry["message"] for entry in record["logs"]][-500:], "evidence_dir": str(evidence)}
        outcome = result.get("status")
        if outcome == "completed":
            record["status"] = "completed"
            if switch_page:
                # "already_page" (nothing tapped) or "switched", and the Page it ended on.
                common.update(page_switch=result.get("page"), page_name=result.get("page_name"))
            if check_followers:
                common.update(followers=result.get("followers"), page_name=result.get("page_name"))
            return finish("completed", None, result, **common)
        if outcome == "blocked":
            # Attention and on hold. A Create Page run that may have tapped Create stays for review.
            common.update(hold_blocked(profile_id, result))
            if create_page and result.get("create_tapped"):
                record["status"] = "needs_review"
                return finish("needs_review", result.get("reason"), result, **common)
            record["status"] = "skipped_auth_required"
            return finish("skipped_auth_required", _blocked_error(result), result if create_page else None, **common)
        if create_page and outcome == "uncertain":
            record["status"] = "uncertain"
            return finish("uncertain", result.get("reason"), result, **common)
        if check_followers and outcome == "skipped":
            # The account acts as the person: no Page header to read until it is switched.
            record["status"] = "skipped"
            return finish("skipped_unsupported", result.get("reason"), result, **common)
        if switch_page and outcome == "skipped":
            # The switcher listed no Page: a retry would not help.
            record["status"] = "skipped"
            return finish("skipped_unsupported", result.get("reason"), result, **common)
        if create_page and outcome == "skipped":
            # The account already acts as a Page on the phone: nothing was made and a retry would not help.
            record["status"] = "skipped"
            return finish("skipped_unsupported", result.get("reason"), result, **common)
        record["status"] = "failed"
        return finish("failed_before_publish", result.get("reason") or
                      f"The phone runner exited with code {record.get('exit_code')}", result, **common)
    except Exception as error:
        record["status"] = "failed"
        return finish("failed_before_publish", f"{type(error).__name__}: {error}")
    finally:
        record["ended_at"] = now_iso()
        record["scheduler_lease"] = None
        record["lifecycle_active"] = False
        android_devices.release_job(serial, holder)


# --- setup's first-use pass -----------------------------------------------------------------------

GET_READY_TIMEOUT_S = 240


def run_get_ready(profile_id: str) -> dict:
    """Setup's pass after login: opens Facebook's Gallery once so its consent screens are answered
    before any job. Holds the phone like a job; nothing is posted. Returns the runner's result."""
    import subprocess
    from backend.services.automation_service import automation_worker_env
    runtime = phone_of(profile_id) or {}
    serial = runtime.get("device_serial")
    holder = f"setup:{profile_id}"
    if not serial or not android_devices.hold_for_job(serial, holder, profile_id):
        return {"status": "failed", "reason": "The phone is running a queued job; try again when it finishes."}
    try:
        opened = android_network.open_account(profile_id, True)
        if not opened["ready"]:
            return {"status": "failed", "reason": f"The phone account is not ready: {opened.get('reason')}"}
        evidence = PROFILES_DIR / profile_id / "automation_evidence" / "setup_get_ready"
        completed = subprocess.run(
            [str(AUTOMATION_PYTHON), "-u", str(PHONE_RUNNER), "--serial", serial, "--user",
             str(runtime["android_user_id"]), "--task", "get_ready", "--evidence-dir", str(evidence)],
            cwd=str(ROOT_DIR), env=automation_worker_env(), capture_output=True, text=True,
            timeout=GET_READY_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return {"status": "failed", "reason": "Facebook did not get ready in time."}
    finally:
        android_devices.release_job(serial, holder)
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith("{"):
            try:
                result = json.loads(line)
            except ValueError:
                continue
            if "status" in result and "event" not in result:
                return result
    return {"status": "failed", "reason": f"The phone runner exited with code {completed.returncode}"}


# --- first comment follow-ups ----------------------------------------------------------------------

def due_comments(queue: dict, now: float) -> list[tuple[dict, dict]]:
    """(execution, post) pairs whose phone comment can start now. Interrupted ones are settled
    without a retry (the send tap may have happened)."""
    due = []
    for batch in queue.get("daily_batches", []):
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                state = execution.get("first_comment_status")
                if state == COMMENT_RUNNING and execution["execution_id"] not in _comments_running:
                    execution["first_comment_status"] = "submission_pending"
                    execution["first_comment_note"] = "The phone comment was interrupted; it was not sent again."
                    execution["_changed"] = True
                elif state == COMMENT_PENDING and execution.get("status") == "published":
                    at = execution.get("phone_comment_due_at")
                    if not at or datetime.fromisoformat(at).timestamp() <= now:
                        due.append((execution, post))
    return due


def dispatch_comments(active_profiles: set[str], queue: dict | None = None) -> list[str]:
    """Starts every due comment whose phone and account are free; returns the started executions.
    Call it on the event loop; the scheduler uses `dispatch_comments_off_loop`."""
    return _start_comments(_claim_comments(active_profiles, queue))


async def dispatch_comments_off_loop(active_profiles: set[str]) -> list[str]:
    """`dispatch_comments`, with the queue read and the phone reservations (adb) in a worker thread."""
    return _start_comments(await asyncio.to_thread(_claim_comments, active_profiles, None))


def _start_comments(claimed: list[tuple[dict, dict, dict]]) -> list[str]:
    for execution, runtime, post in claimed:
        asyncio.create_task(run_comment(execution["execution_id"], runtime, post))
    return [execution["execution_id"] for execution, _, _ in claimed]


def _due_and_save(queue: dict, find=None) -> list:
    due = (find or due_comments)(queue, time.time())
    changed = False
    for batch in queue.get("daily_batches", []):
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                if execution.pop("_changed", None):
                    changed = True
    if changed:
        save_posting_queue(queue)
    return due


def _claim_comments(active_profiles: set[str], queue: dict | None) -> list[tuple[dict, dict, dict]]:
    """Reserves the phone for every due comment whose phone and account are free; saves the queue."""
    if queue is None:
        with _QUEUE_IO_LOCK:  # a fresh copy, saved before anyone else writes
            queue = load_recent_queue()
            due = _due_and_save(queue)
    else:
        due = _due_and_save(queue)
    return _claim_phones(due, "comment", active_profiles, queue)


def _claim_phones(due: list[tuple[dict, dict]], kind: str, active_profiles: set[str],
                  queue: dict) -> list[tuple[dict, dict, dict]]:
    """Reserves the phone (holder `kind:execution`) for each due follow-up whose phone and account are free."""
    started = []
    for execution, post in due:
        profile_id = execution["profile_id"]
        runtime = phone_of(profile_id)
        if runtime and phone_busy(runtime["device_serial"]):
            from backend.services import auto_warming
            auto_warming.yield_phone_for_post(queue, runtime["device_serial"])
        if not runtime or profile_id in active_profiles or phone_busy(runtime["device_serial"]):
            continue
        if not android_devices.hold_for_job(runtime["device_serial"], f"{kind}:{execution['execution_id']}", profile_id):
            continue
        active_profiles.add(profile_id)
        started.append((execution, runtime, post))
    return started


def request_comment_retry(execution_id: str) -> dict:
    """The queue's Retry for a phone comment that was not found: queue it again, any post age."""
    with _QUEUE_IO_LOCK:
        queue = load_posting_queue()
        match = find_queue_execution(queue, execution_id)
        if not match or match["execution"].get("first_comment_status") != "failed_input_not_found":
            raise RuntimeError("Comment retry is allowed only after the post was not found")
        match["execution"].update(first_comment_status=COMMENT_PENDING, phone_comment_due_at=None,
                                  phone_comment_any_age=True, first_comment_note=None)
        save_posting_queue(queue)
    return {"success": True, "status": COMMENT_PENDING}


async def run_comment(execution_id: str, runtime: dict, post: dict) -> None:
    from backend.services.automation_service import active_automation_tasks
    from backend.services import container_lifecycle as lifecycle
    serial = runtime["device_serial"]
    holder = f"comment:{execution_id}"
    queue = load_queue_for(execution_id)
    match = find_queue_execution(queue, execution_id)
    execution = match["execution"] if match else None
    if not execution or execution.get("first_comment_status") != COMMENT_PENDING:
        android_devices.release_job(serial, holder)
        return
    profile_id = execution["profile_id"]
    try:  # the same account lock the post jobs and browser tasks use
        token = lifecycle.acquire(profile_id, execution_id)
    except RuntimeError:
        android_devices.release_job(serial, holder)
        return
    _comments_running.add(execution_id)
    started = {"first_comment_status": COMMENT_RUNNING, "comment_retry_started_at": now_iso()}
    execution.update(started)
    _update(execution_id, None, lambda fresh: fresh.update(started))  # on a fresh copy, under the lock
    record = {"profile_id": profile_id, "task": "comment", "status": "running", "started_at": now_iso(),
              "ended_at": None, "logs": [], "result": None, "error": None, "process": None,
              "queue_execution_id": execution_id, "last_activity_at": now_iso(), "surface": "phone"}
    active_automation_tasks[profile_id] = record
    sent: list[bool] = []
    result: dict = {}
    try:
        opened = await asyncio.to_thread(android_network.open_account, profile_id, True)
        _note_companion(record, opened)
        if not opened["ready"]:
            result = {"comment": "not_started", "comment_reason": f"The phone account is not ready: {opened.get('reason')}"}
        else:
            args = ["--serial", serial, "--user", str(runtime["android_user_id"]), "--task", "comment",
                    "--kind", "reel" if post.get("type") == "reel" else "photo",
                    "--caption", execution.get("spun_caption") or post.get("base_caption") or "",
                    "--comment", execution.get("first_comment", post.get("first_comment")) or "",
                    # The post's own folder, so the job shows its comment screenshots after the upload ones.
                    "--evidence-dir", str(PROFILES_DIR / profile_id / "automation_evidence" / execution_id)]
            # The looks are timed from when the upload was confirmed; a reel's upload can take minutes.
            confirmed = execution.get("published_at") or execution.get("publish_tapped_at")
            if confirmed and not execution.get("phone_comment_any_age"):
                args += ["--published-ago", str(max(0, int(time.time() - datetime.fromisoformat(confirmed).timestamp())))]
            elif execution.get("phone_comment_any_age"):
                # A Retry, maybe hours later: any post since the publish tap. At any age the newest post with
                # a time label in view would do, and a tall reel's label hides under the profile's tab bar.
                tapped = execution.get("publish_tapped_at") or confirmed
                if tapped:
                    args += ["--posted-ago", str(max(0, int(time.time() - datetime.fromisoformat(tapped).timestamp())))]
            result = await _run_runner(args, record, lambda e: sent.append(True) if e.get("event") == "about_to_comment" else None,
                                       (serial, holder))
    except Exception as error:
        result = {"comment": "uncertain" if sent else "not_started", "comment_reason": f"{type(error).__name__}: {error}"}
    finally:
        record["ended_at"] = now_iso()
        _comments_running.discard(execution_id)
        android_devices.release_job(serial, holder)
        await lifecycle.release(profile_id, token, _never_stop)
    comment = result.get("comment")
    block = hold_blocked(profile_id, result) if result.get("account_blocked") else {}
    status = _comment_status(comment, bool(sent))
    record["status"] = "completed" if status == "submitted_verified" else "failed"

    def change(ex):
        ex["first_comment_status"] = status
        ex.update(block)
        ex["comment_retry_ended_at"] = record["ended_at"]
        ex["first_comment_note"] = result.get("comment_reason") or result.get("reason")
        if status == "submitted_verified":
            ex["first_comment_verified_at"] = record["ended_at"]
        if status == COMMENT_PENDING:  # the phone was not ready: try again on a later pass, a few times
            ex["phone_comment_starts"] = (ex.get("phone_comment_starts") or 0) + 1
            if ex["phone_comment_starts"] >= MAX_COMMENT_STARTS:
                ex["first_comment_status"] = "failed_input_not_found"
            ex["phone_comment_due_at"] = datetime.fromtimestamp(time.time() + 120, tz=timezone.utc).isoformat()
        ex["logs"] = [*execution_logs(ex), *[f"[Phone comment] {e['message']}" for e in record["logs"]]][-500:]
    _update(execution_id, None, change)


async def _never_stop(profile_id: str) -> dict:
    return {"stopped": False, "reason": "phone_account"}


# --- upload rechecks -------------------------------------------------------------------------------

def _tapped_after(queue: dict, execution: dict) -> bool:
    """The same account tapped publish on another post after this one: the profile's newest post may be that
    one, so a recheck could take it for this reel."""
    mine = execution.get("publish_tapped_at")
    for batch in queue.get("daily_batches", []):
        for post in batch.get("posts", []):
            for other in post.get("executions", []):
                if (other is not execution and other.get("profile_id") == execution.get("profile_id")
                        and mine and (other.get("publish_tapped_at") or "") > mine):
                    return True
    return False


def due_rechecks(queue: dict, now: float) -> list[tuple[dict, dict]]:
    """(execution, post) pairs whose upload recheck can start now. A paused batch waits. An interrupted
    recheck starts again: it sends nothing."""
    due = []
    for batch in queue.get("daily_batches", []):
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                state = execution.get("phone_recheck_status")
                if state not in (RECHECK_PENDING, RECHECK_RUNNING):
                    continue
                if execution.get("status") != "uncertain":  # settled meanwhile, by the person or otherwise
                    execution.update(phone_recheck_status=None, _changed=True)
                    continue
                if state == RECHECK_RUNNING:
                    if execution["execution_id"] in _rechecks_running:
                        continue
                    execution.update(phone_recheck_status=RECHECK_PENDING, _changed=True)
                if _tapped_after(queue, execution):
                    execution.update(phone_recheck_status="superseded", phone_recheck_note=RECHECK_NOTES["superseded"],
                                     _changed=True)
                    continue
                at = execution.get("phone_recheck_due_at")
                if batch.get("paused") or (at and datetime.fromisoformat(at).timestamp() > now):
                    continue
                due.append((execution, post))
    return due


def _claim_rechecks(active_profiles: set[str]) -> list[tuple[dict, dict, dict]]:
    with _QUEUE_IO_LOCK:
        queue = load_recent_queue()
        due = _due_and_save(queue, due_rechecks)
    return _claim_phones(due, "recheck", active_profiles, queue)


async def dispatch_rechecks_off_loop(active_profiles: set[str]) -> list[str]:
    """Starts every due upload recheck whose phone and account are free; returns the started executions.
    The queue read and the phone reservations (adb) run in a worker thread."""
    claimed = await asyncio.to_thread(_claim_rechecks, active_profiles)
    for execution, runtime, post in claimed:
        asyncio.create_task(run_recheck(execution["execution_id"], runtime, post))
    return [execution["execution_id"] for execution, _, _ in claimed]


def recheck_fields(result: dict, execution: dict, post: dict, at: str) -> dict:
    """The queue fields a recheck's result sets. A reel found on the Page is published, like the person's
    "published" review, and its first comment becomes due; anything else keeps the post unconfirmed."""
    found = result.get("status") == "published" and result.get("recheck") == "found"
    if found:
        fields = {"status": "published", "stage": "published", "published_at": at, "error": None,
                  "phone_recheck_status": "found", "phone_recheck_note": None,
                  "review_status": "resolved_published",
                  "review_note": "Confirmed on the Page by the upload recheck after Facebook was started again",
                  "media_left_on_phone": result.get("media_left")}
        if execution.get("first_comment", post.get("first_comment")):
            fields.update(first_comment_status=COMMENT_PENDING, phone_comment_due_at=at, phone_comment_any_age=True)
        return fields
    outcome = result.get("recheck") or "not_started"
    starts = (execution.get("phone_recheck_starts") or 0) + 1
    fields = {"phone_recheck_starts": starts, "phone_recheck_note": RECHECK_NOTES.get(outcome, RECHECK_NOTES["not_found"])}
    if outcome == "not_started" and starts < MAX_RECHECK_STARTS:
        fields.update(phone_recheck_status=RECHECK_PENDING,
                      phone_recheck_due_at=datetime.fromtimestamp(time.time() + RECHECK_RETRY_S, tz=timezone.utc).isoformat())
    else:
        fields["phone_recheck_status"] = outcome
    return fields


async def run_recheck(execution_id: str, runtime: dict, post: dict) -> None:
    from backend.services.automation_service import active_automation_tasks
    from backend.services import container_lifecycle as lifecycle
    serial = runtime["device_serial"]
    holder = f"recheck:{execution_id}"
    queue = load_queue_for(execution_id)
    match = find_queue_execution(queue, execution_id)
    execution = match["execution"] if match else None
    if not execution or execution.get("phone_recheck_status") != RECHECK_PENDING or execution.get("status") != "uncertain":
        android_devices.release_job(serial, holder)
        return
    profile_id = execution["profile_id"]
    try:  # the same account lock the post jobs and browser tasks use
        token = lifecycle.acquire(profile_id, execution_id)
    except RuntimeError:
        android_devices.release_job(serial, holder)
        return
    _rechecks_running.add(execution_id)
    started = {"phone_recheck_status": RECHECK_RUNNING, "phone_recheck_started_at": now_iso()}
    _update(execution_id, None, lambda fresh: fresh.update(started))
    record = {"profile_id": profile_id, "task": "recheck", "status": "running", "started_at": now_iso(),
              "ended_at": None, "logs": [], "result": None, "error": None, "process": None,
              "queue_execution_id": execution_id, "last_activity_at": now_iso(), "surface": "phone"}
    active_automation_tasks[profile_id] = record
    result: dict = {}
    try:
        opened = await asyncio.to_thread(android_network.open_account, profile_id, True)
        _note_companion(record, opened)
        if not opened["ready"]:
            result = {"status": "uncertain", "recheck": "not_started",
                      "reason": f"The phone account is not ready: {opened.get('reason')}"}
        else:
            tapped = execution.get("publish_tapped_at") or execution.get("started_at") or now_iso()
            args = ["--serial", serial, "--user", str(runtime["android_user_id"]), "--task", "recheck", "--kind", "reel",
                    "--caption", execution.get("spun_caption") or post.get("base_caption") or "",
                    "--published-ago", str(max(0, int(time.time() - datetime.fromisoformat(tapped).timestamp()))),
                    "--evidence-dir", str(PROFILES_DIR / profile_id / "automation_evidence" / execution_id)]
            if execution.get("media_left_on_phone"):
                args += ["--media-uri", execution["media_left_on_phone"]]
            result = await _run_runner(args, record, lambda event: None, (serial, holder))
    except Exception as error:  # it sends nothing: the post stays as it was
        result = {"status": "uncertain", "recheck": "not_started", "reason": f"{type(error).__name__}: {error}"}
    finally:
        record["ended_at"] = now_iso()
        _rechecks_running.discard(execution_id)
        android_devices.release_job(serial, holder)
        await lifecycle.release(profile_id, token, _never_stop)
    block = hold_blocked(profile_id, result) if result.get("account_blocked") else {}
    record["status"] = "completed" if result.get("recheck") == "found" else "failed"

    def change(ex):
        if ex.get("status") != "uncertain":  # the person settled it while the recheck ran
            ex["phone_recheck_status"] = None
            return
        ex.update(recheck_fields(result, ex, post, record["ended_at"]), **block)
        ex["phone_recheck_ended_at"] = record["ended_at"]
        history = ex.get("stage_history") if isinstance(ex.get("stage_history"), list) else []
        if ex.get("status") == "published":
            ex["stage_history"] = [*history, {"stage": "published", "timestamp": record["ended_at"],
                                              "reason": "upload_recheck_found"}]
        ex["logs"] = [*execution_logs(ex), *[f"[Upload recheck] {e['message']}" for e in record["logs"]]][-500:]
    _update(execution_id, None, change)
