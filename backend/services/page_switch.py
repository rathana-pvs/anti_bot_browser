"""Switch to Page on phone: a phone account acting as the person switches into its first Page.

Started from a phone's account list with the ticked accounts.

- A run: one queue item per account, a warming item in ``switch_page`` mode, so it takes the same account
  and phone locks (and waits out a rooted phone) like any other job.
- An account already on a Page ends ``completed`` without a tap; one whose switcher lists no Page ends
  skipped. The Page's header is read either way, so Page Manager links the Page like after a warming visit.

Switching is idempotent (a second run finds the account on its Page), so a run with no result can be queued
again.
"""

from __future__ import annotations

from datetime import datetime

from backend.config import PROFILES_DIR
from backend.stores import accounts as account_store

BATCH_PREFIX = "page_switch_"
EXECUTION_PREFIX = "exec_page_switch_"
OPEN_STATUSES = {"pending", "ready", "preparing", "running"}
RUN_OPTIONS = {"switch_page": True, "surface": "profile", "max_seconds": 300}


def _config(profile_id: str) -> dict:
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        raise ValueError("Unknown account")
    folder = PROFILES_DIR / profile_id
    if not account_store.exists(folder):
        raise ValueError("Account not found")
    try:
        return account_store.read(folder)
    except (OSError, ValueError):
        raise ValueError("Account not found") from None


def is_page_switch_batch(batch: dict) -> bool:
    return str(batch.get("batch_id", "")).startswith(BATCH_PREFIX)


def open_run(queue: dict, profile_id: str) -> dict | None:
    for batch in queue.get("daily_batches") or []:
        if not is_page_switch_batch(batch):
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
        config = _config(profile_id)
    except ValueError as error:
        return str(error)
    if (config.get("runtime") or {}).get("kind") != android_devices.ANDROID_RUNTIME:
        return "Switch to Page runs on phone accounts only."
    if android_devices.detached_reason(config.get("runtime")):
        return "This account lost its phone user."
    if account_hold.on_hold(config):
        return "The account is on hold; release it first."
    if open_run(queue, profile_id):
        return "This account already has a Switch to Page run waiting."
    return None


def add_run(queue: dict, profile_id: str, now: datetime) -> dict:
    """One Switch to Page item for this account in today's batch, which starts right away."""
    day = now.astimezone().date().isoformat()
    batch_id = f"{BATCH_PREFIX}{day}"
    batches = queue.setdefault("daily_batches", [])
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        batch = {
            "batch_id": batch_id, "name": f"Switch to Page · {day}", "created_at": now.isoformat(),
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
        "stage_history": [{"stage": "pending", "timestamp": stamp, "reason": "page_switch_requested"}],
        "preparation_mode": "off", "preparation_status": "not_requested",
        "retry_count": 0, "error": None, "published_at": None, "logs": [],
        "switch_page": True,
    }
    batch["posts"].append({
        "post_id": f"page_switch_{index + 1}", "type": "warming", "media_file": "", "base_caption": "",
        "first_comment": None, "scrolls": 1, "warming_options": dict(RUN_OPTIONS),
        "ai_spin": False, "executions": [execution],
    })
    return execution
