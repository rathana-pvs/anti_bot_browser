"""Check followers on phone: a phone account reads its Page's follower count from its own profile, once.

Started from a phone's account list with the ticked accounts.

- A run: one queue item per account, a warming item in ``check_followers`` mode, so it takes the same account
  and phone locks (and waits out a rooted phone) like any other job. It browses nothing: Facebook, the
  profile, one read of its header, out — quick and light on traffic.
- The reading goes where a warming visit's does (`facebook_page.record_from_result`): the account's
  ``facebook_page.json`` and Page Manager, which adds it to the Page's follower history.
- An account acting as the person ends skipped (no Page header to read).

Read-only, so a run with no result can simply be queued again.
"""

from __future__ import annotations

from datetime import datetime

from backend.services import page_switch

BATCH_PREFIX = "followers_check_"
EXECUTION_PREFIX = "exec_followers_check_"
OPEN_STATUSES = page_switch.OPEN_STATUSES
RUN_OPTIONS = {"check_followers": True, "surface": "profile", "max_seconds": 120}


def is_followers_check_batch(batch: dict) -> bool:
    return str(batch.get("batch_id", "")).startswith(BATCH_PREFIX)


def open_run(queue: dict, profile_id: str) -> dict | None:
    for batch in queue.get("daily_batches") or []:
        if not is_followers_check_batch(batch):
            continue
        for post in batch.get("posts") or []:
            for execution in post.get("executions") or []:
                if execution.get("profile_id") == profile_id and execution.get("status") in OPEN_STATUSES:
                    return execution
    return None


def ready_reason(profile_id: str, queue: dict) -> str | None:
    """Why this account cannot be queued now, or None."""
    from backend.services import account_hold, android_devices
    try:
        config = page_switch._config(profile_id)
    except ValueError as error:
        return str(error)
    if (config.get("runtime") or {}).get("kind") != android_devices.ANDROID_RUNTIME:
        return "Check followers runs on phone accounts only."
    if android_devices.detached_reason(config.get("runtime")):
        return "This account lost its phone user."
    if account_hold.on_hold(config):
        return "The account is on hold; release it first."
    if open_run(queue, profile_id):
        return "This account already has a Check followers run waiting."
    return None


def add_run(queue: dict, profile_id: str, now: datetime) -> dict:
    """One Check followers item for this account in today's batch, which starts right away."""
    day = now.astimezone().date().isoformat()
    batch_id = f"{BATCH_PREFIX}{day}"
    batches = queue.setdefault("daily_batches", [])
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        batch = {
            "batch_id": batch_id, "name": f"Check followers · {day}", "created_at": now.isoformat(),
            "target_profiles": [], "profile_execution_order": [], "posting_order_per_profile": {},
            "schedule_window": {"start_now": True, "profile_stagger_seconds": 0, "batch_iteration_delay_seconds": 0,
                                "session_preparation_mode": "off", "execution_flow": "resource_bounded"},
            "posts": [],
        }
        batches.append(batch)
    if profile_id not in batch["target_profiles"]:
        batch["target_profiles"].append(profile_id)
        batch["profile_execution_order"].append(profile_id)
    index = len(batch["posts"])
    stamp = now.isoformat()
    execution = {
        "execution_id": f"{EXECUTION_PREFIX}{int(now.timestamp() * 1000)}_{index}",
        "profile_id": profile_id, "scheduled_at": stamp, "batch_iteration_index": index,
        "spun_caption": "", "status": "pending", "stage": "pending",
        "stage_history": [{"stage": "pending", "timestamp": stamp, "reason": "followers_check_requested"}],
        "preparation_mode": "off", "preparation_status": "not_requested",
        "retry_count": 0, "error": None, "published_at": None, "logs": [],
        "check_followers": True,
    }
    batch["posts"].append({
        "post_id": f"followers_check_{index + 1}", "type": "warming", "media_file": "", "base_caption": "",
        "first_comment": None, "scrolls": 1, "warming_options": dict(RUN_OPTIONS),
        "ai_spin": False, "executions": [execution],
    })
    return execution
