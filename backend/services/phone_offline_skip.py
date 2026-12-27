"""Jobs left on a disconnected phone end with their batch instead of waiting for the phone.

A phone that drops off (a flat battery, a loose cable) keeps its jobs waiting while the rest of the batch
runs: if it comes back in time, they run in the same batch. Once nothing else in the batch is left to do
and the phone has been gone for `OFFLINE_SKIP_AFTER_S` without a break, its jobs are skipped. Plugging
the phone in the next morning then starts nothing at the wrong hour; Re-run still starts any of them.

Only waiting jobs with no attempt under way are skipped: nothing was published, so there is no attempt
to fence and nothing that could be published twice. A job the person re-ran by hand is never skipped. Cloud-owned jobs are left to the cloud. ADB itself not
answering is not a disconnected phone, so a PC-side ADB fault skips nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

OFFLINE_SKIP_AFTER_S = 10 * 60
SKIPPED_STATUS = "skipped_phone_offline"
SKIP_REASON = "phone_offline_at_batch_end"
SKIP_ERROR = ("The phone was not connected when the rest of the batch finished, so this job was skipped. "
              "Re-run it to post now.")
UNFINISHED_STATUSES = {"pending", "ready", "running", "preparing"}


MANUAL_RETRY_REASONS = {"manual_retry", "batch_manual_retry"}
# network_recovery.ACTIVE_STATES: a network recovery still deciding about the job.
ACTIVE_RECOVERY_STATES = {"waiting_network", "confirming_network", "waiting_review", "ready", "retrying"}


def _skippable(execution: dict) -> bool:
    """Waiting with no attempt under way (a pending job was never published: an attempt that might have
    been is uncertain, not pending), not owned by the cloud, no recovery in progress, and not a job the
    person re-ran by hand: that one waits for its phone however long it takes."""
    history = execution.get("stage_history")
    last_reason = (history[-1] or {}).get("reason") if isinstance(history, list) and history else None
    return (execution.get("status") == "pending" and not execution.get("cloud_attempt_id")
            and not execution.get("scheduler_lease")
            and not execution.get("container_cleanup_in_progress")
            and (execution.get("network_recovery") or {}).get("state") not in ACTIVE_RECOVERY_STATES
            and last_reason not in MANUAL_RETRY_REASONS)


def stranded_executions(queue: dict | None, serial_of: Callable[[str], str | None],
                        offline_for_s: Callable[[str], float]) -> list[str]:
    """Execution ids to skip: in each unpaused batch whose only unfinished jobs are on phones that have
    been disconnected for at least `OFFLINE_SKIP_AFTER_S`."""
    stranded: list[str] = []
    offline: dict[str, bool] = {}

    def long_offline(serial: str) -> bool:
        if serial not in offline:
            offline[serial] = offline_for_s(serial) >= OFFLINE_SKIP_AFTER_S
        return offline[serial]

    for batch in (queue or {}).get("daily_batches", []):
        if batch.get("paused"):
            continue
        candidates: list[str] = []
        finished = True
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                if execution.get("status") not in UNFINISHED_STATUSES:
                    continue
                if execution.get("cloud_attempt_id"):
                    continue  # the cloud decides about its own jobs; they don't hold the batch open either
                serial = serial_of(execution.get("profile_id") or "") if _skippable(execution) else None
                if serial and long_offline(serial):
                    candidates.append(execution["execution_id"])
                    continue
                finished = False  # work that can still run here: the batch is not done
                break
            if not finished:
                break
        if finished:
            stranded.extend(candidates)
    return stranded


def mark_skipped(queue: dict, execution_ids: set[str], now: str | None = None) -> list[str]:
    """Marks the jobs skipped in `queue` (re-checked, since the queue may have moved on); returns those changed."""
    now = now or datetime.now(timezone.utc).isoformat()
    changed = []
    for batch in queue.get("daily_batches", []):
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                if execution.get("execution_id") not in execution_ids or not _skippable(execution):
                    continue
                execution.update(status=SKIPPED_STATUS, stage=SKIPPED_STATUS, error=SKIP_ERROR,
                                 ended_at=now, stage_updated_at=now)
                execution.setdefault("stage_history", []).append(
                    {"stage": SKIPPED_STATUS, "timestamp": now, "reason": SKIP_REASON})
                changed.append(execution["execution_id"])
    return changed


def _serial_of(profile_id: str) -> str | None:
    from backend.services import android_devices, android_jobs
    phone = android_jobs.phone_of(profile_id)
    return android_devices.canonical_serial(phone["device_serial"]) if phone and phone.get("device_serial") else None


def skip_jobs_on_disconnected_phones(queue: dict | None = None) -> list[str]:
    """Run by the dispatcher before each pass. Reads the queue, and writes it only when something is skipped."""
    from backend.services import android_devices
    from backend.services.queue_service import load_recent_queue, load_posting_queue, save_posting_queue, \
        with_queue_claim_lock
    snapshot = queue if queue is not None else load_recent_queue()
    ids = set(stranded_executions(snapshot, _serial_of, android_devices.offline_for_s))
    if not ids:
        return []

    def apply():
        current = load_posting_queue()
        # Checked again under the lock against the queue as it is now.
        still = ids & set(stranded_executions(current, _serial_of, android_devices.offline_for_s))
        changed = mark_skipped(current, still)
        if changed and not save_posting_queue(current):
            raise OSError("Could not save the skipped jobs")
        return changed

    changed = with_queue_claim_lock(apply)
    if changed:
        print(f"[Queue Dispatcher] Skipped {len(changed)} job(s) whose phone stayed disconnected past the end of the batch")
    return changed
