"""Account health stages, worked out from each account's own activity history.

The stage is advice for the user, never a block: the post creator warns about
accounts that are new, resting or need attention, and the user decides. The one
exception is On hold, which the user sets on purpose (see account_hold).

History is kept in its own file because the posting queue can be cleared.
Every finished queue execution is copied into it once, keyed by its id.
"""

import json
import threading
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.config import DATA_DIR, PROFILES_DIR
from backend.services import account_hold
from backend.services.account_check import CHECK_EXECUTION_PREFIX
from backend.services.profile_service import atomic_write_json
from automation.live_account_status import ACCOUNT_BLOCK_ERRORS
from backend.stores import accounts as account_store

HISTORY_FILE = DATA_DIR / "account_history.json"
HISTORY_DAYS = 120

STAGES = ("new", "warming_up", "ready", "resting", "attention", "on_hold")
# Stages a user may set by hand; resting and attention always come from history.
OVERRIDE_STAGES = ("new", "warming_up", "ready")

NEW_DAYS = 7
WARMING_UP_DAYS = 21
READY_MIN_POSTS = 10
DAILY_POST_LIMITS = {"new": 0, "warming_up": 2, "ready": 4}
PUSHBACK_REST_HOURS = 72

SUCCESS_STATUSES = {"published", "completed"}
FAILURE_STATUSES = {"failed", "failed_before_publish", "skipped_session_unverified"}
RECORDED_STATUSES = SUCCESS_STATUSES | FAILURE_STATUSES | {
    "uncertain", "needs_review", "failed_after_publish", "skipped_auth_required", "skipped_personal_profile",
}
# Facebook itself refused the action, as opposed to a slow proxy or our own error.
PUSHBACK_MARKERS = ("rejected", "blocked", "restricted")

_lock = threading.Lock()


def _parse(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _load_history() -> dict:
    try:
        value = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    profiles = value.get("profiles") if isinstance(value, dict) else None
    return profiles if isinstance(profiles, dict) else {}


@lru_cache(maxsize=512)
def _identity_restriction_evidence(profiles_dir: str, profile_id: str, evidence_dir: str,
                                   execution_id: str, lease_id: str) -> bool:
    """Read a confirmed publishing restriction from this attempt's local evidence.

    Generic publish_rejected errors are not enough: network and UI failures
    must stay job-level problems. Keep the detected restriction in history.
    """
    try:
        parent = (Path(profiles_dir) / profile_id / "automation_evidence").resolve()
        directory = Path(evidence_dir).resolve()
        if directory == parent or not directory.is_relative_to(parent):
            return False
        attempt = json.loads((directory / "attempt.json").read_text(encoding="utf-8"))
        if attempt.get("execution_id") != execution_id or not lease_id or attempt.get("lease_id") != lease_id:
            return False
        for path in directory.glob("*_publication_verification.json"):
            if not path.resolve().is_relative_to(directory) or path.stat().st_size > 64 * 1024:
                continue
            metadata = json.loads(path.read_text(encoding="utf-8"))
            if (metadata.get("label") in {"publication_verification", "reel_publication_verification"}
                    and metadata.get("state") == "error_dialog"
                    and isinstance(metadata.get("signals"), list)
                    and any(signal in {"confirm your identity", "verify your account"}
                            for signal in metadata["signals"] if isinstance(signal, str))):
                return True
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return False


IDENTITY_VERIFICATION_ERROR = "Facebook requires identity verification before this Page can publish. Open the Facebook app on your phone and follow its instructions."


def requires_identity_verification(execution: dict) -> bool:
    if execution.get("error") == IDENTITY_VERIFICATION_ERROR:
        return True
    lease = execution.get("scheduler_lease") or execution.get("last_scheduler_lease") or {}
    return bool(execution.get("error") in {"publish_rejected", "reel_publish_rejected"}
                and execution.get("evidence_dir")
                and _identity_restriction_evidence(str(PROFILES_DIR), execution.get("profile_id", ""),
                    str(execution["evidence_dir"]), execution.get("execution_id", ""), lease.get("lease_id", "")))


def _entry(execution: dict, kind: str) -> dict | None:
    status = execution.get("status")
    if status not in RECORDED_STATUSES:
        return None
    times = [execution.get(key) for key in ("published_at", "ended_at", "stage_updated_at", "scheduled_at")]
    at = next((value for value in times if _parse(value)), None)
    if at is None:
        return None
    entry = {"at": at, "kind": kind or "post", "status": status, "error": (execution.get("error") or "")[:200]}
    # A phone job that met Facebook's identity check marks the account only: an uncertain post stays uncertain,
    # since the check can come after the publish tap while the post is still uploading.
    if requires_identity_verification(execution) or execution.get("account_block") == "identity_verification_required":
        entry["attention_reason"] = "identity_verification_required"
    elif execution.get('error') == ACCOUNT_BLOCK_ERRORS['account_locked']:
        entry['attention_reason'] = 'account_locked'
    if execution.get("facebook_identity") in ("page", "personal"):
        entry["identity"] = execution["facebook_identity"]
    return entry


def history_kind(post: dict) -> str | None:
    """The item's kind in the history. Update email, Create Page, Switch to Page and Check followers run as warming items in the queue but
    browse nothing, so they are never counted as warm-up visits."""
    if post.get("type") == "warming" and (post.get("warming_options") or {}).get("add_email"):
        return "email_update"
    if post.get("type") == "warming" and (post.get("warming_options") or {}).get("create_page"):
        return "page_create"
    if post.get("type") == "warming" and (post.get("warming_options") or {}).get("switch_page"):
        return "page_switch"
    if post.get("type") == "warming" and (post.get("warming_options") or {}).get("check_followers"):
        return "followers_check"
    return post.get("type")


def sync_history(queue: dict, now: datetime | None = None) -> dict:
    """Copy finished queue executions into the history and return it by profile."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=HISTORY_DAYS)
    with _lock:
        history = _load_history()
        changed = False
        for batch in queue.get("daily_batches") or []:
            for post in batch.get("posts") or []:
                for execution in post.get("executions") or []:
                    profile_id, execution_id = execution.get("profile_id"), execution.get("execution_id")
                    entry = _entry(execution, history_kind(post))
                    if not (profile_id and execution_id and entry):
                        continue
                    entries = history.setdefault(profile_id, {})
                    previous = entries.get(execution_id) or {}
                    if (previous.get("attention_reason") and previous.get("at") == entry["at"]
                            and previous.get("status") == entry["status"]):
                        entry.setdefault("attention_reason", previous["attention_reason"])
                    if entries.get(execution_id) != entry:
                        entries[execution_id] = entry
                        changed = True
        for profile_id, entries in history.items():
            for execution_id in [key for key, entry in entries.items() if (_parse(entry.get("at")) or now) < cutoff]:
                del entries[execution_id]
                changed = True
        if changed:
            atomic_write_json(HISTORY_FILE, {"version": 1, "profiles": history})
        if not getattr(queue, "partial", False):
            global _full_history_synced
            _full_history_synced = True
        return history


_full_history_synced = False


def history_queue() -> dict:
    """The queue to sync the history from: the whole queue once after start, then
    the recent one. The history file keeps every older entry, so re-reading months
    of finished runs on every poll only cost CPU."""
    from backend.services.queue_service import load_posting_queue, load_recent_queue
    return load_recent_queue() if _full_history_synced else load_posting_queue()


def current_health(now: datetime | None = None) -> dict:
    return all_health(history_queue(), now)


def entries_for(history: dict, profile_id: str) -> list[dict]:
    """One account's history entries, each carrying its queue execution id."""
    return [{**entry, "execution_id": execution_id} for execution_id, entry in (history.get(profile_id) or {}).items()]


def _evidence(*entries) -> list[dict]:
    """The queue items behind a stage, so the user can open them."""
    return [{key: entry.get(key) for key in ("execution_id", "at", "kind", "status", "error")}
            for entry in entries if entry and entry.get("execution_id")]


def _zone(config: dict):
    name = (config.get("fingerprint") or {}).get("timezone") or (config.get("requested_environment") or {}).get("timezone")
    try:
        return ZoneInfo(name) if name else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def manual_stage(config: dict) -> str | None:
    account = config.get("account") or {}
    override = account.get("stage_override")
    if override in OVERRIDE_STAGES:
        return override
    # Accounts marked "Warm-up complete" before stages existed count as ready.
    return "ready" if account.get("warming_complete") is True else None


def compute(config: dict, entries: list[dict], now: datetime | None = None) -> dict:
    """The account's stage, why, and what is suggested for today."""
    now = now or datetime.now(timezone.utc)
    entries = sorted((entry for entry in entries if _parse(entry.get("at"))), key=lambda entry: entry["at"])
    zone = _zone(config)
    local_now = now.astimezone(zone)
    today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = (today_start + timedelta(days=1)).astimezone(timezone.utc)

    posts = [entry for entry in entries if entry["status"] == "published" and entry.get("kind") != "warming"]
    visits = [entry for entry in entries if entry.get("kind") == "warming" and entry["status"] == "completed"]
    successes = [entry for entry in entries if entry["status"] in SUCCESS_STATUSES]
    posts_today = sum(1 for entry in posts if _parse(entry["at"]).astimezone(zone) >= today_start)
    starts = [value for value in [_parse(config.get("created_at"))] + [_parse(entries[0]["at"]) if entries else None] if value]
    age_days = max(0, (now - min(starts)).days) if starts else 0

    override = manual_stage(config)
    if override:
        growth, reason = override, "Set by hand in the account settings."
    elif age_days < NEW_DAYS or not successes:
        growth = "new"
        reason = "No finished sessions yet." if not successes else f"Only {age_days} days of history."
    elif age_days < WARMING_UP_DAYS or len(posts) < READY_MIN_POSTS:
        growth = "warming_up"
        reason = f"{age_days} days of history and {len(posts)} posts."
    else:
        growth, reason = "ready", f"{age_days} days of history and {len(posts)} posts without recent problems."
    limit = DAILY_POST_LIMITS[growth]
    result = {
        "stage": growth, "growth_stage": growth, "reason": reason, "manual": bool(override),
        "until": None, "age_days": age_days, "posts": len(posts), "posts_today": posts_today,
        "daily_limit": limit, "last_post_at": posts[-1]["at"] if posts else None,
        "last_visit_at": visits[-1]["at"] if visits else None,
    }

    hold = account_hold.on_hold(config)
    note = (hold or {}).get("note") or ""

    def attention(reason: str, entry: dict) -> dict:
        # A Facebook checkpoint outranks the hold in the stage; the hold still stops all automatic work.
        # The reason stays about Facebook: it is kept with the identity after the account is gone.
        if hold:
            result.update(held_since=hold["since"], hold_note=note)
        result.update(stage="attention", reason=reason, evidence=_evidence(entry))
        return result

    restriction = next((entry for entry in reversed(entries)
                        if entry.get("attention_reason") in {"identity_verification_required", "account_locked"}), None)
    # A read-only visit cannot see a publishing block, so only a publication clears it, or a passed Check now:
    # the user ran it to say the verification is done. A publish Facebook still refuses brings it back.
    checks = [entry for entry in entries if entry["status"] == "completed"
              and str(entry.get("execution_id", "")).startswith(CHECK_EXECUTION_PREFIX)]
    cleared_at = max(posts[-1]["at"] if posts else "", checks[-1]["at"] if checks else "")
    # "I fixed it on the phone": the person says Facebook's check is done. A later block flags it again.
    marked = _parse((config.get("account") or {}).get("attention_cleared_at"))

    def cleared(entry: dict) -> bool:
        return bool(marked and marked >= _parse(entry["at"]))

    if restriction and restriction["at"] > cleared_at and not cleared(restriction):
        reason = (ACCOUNT_BLOCK_ERRORS['account_locked'] if restriction['attention_reason'] == 'account_locked'
                  else "Facebook requires identity verification before this Page can publish. Complete the verification requested by Facebook.")
        return attention(reason, restriction)

    last_success = successes[-1]["at"] if successes else ""
    checkpoint = next((entry for entry in reversed(entries) if entry["status"] == "skipped_auth_required"), None)
    if checkpoint and checkpoint["at"] > last_success and not cleared(checkpoint):
        reason = (ACCOUNT_BLOCK_ERRORS['account_locked'] if checkpoint.get('error') == ACCOUNT_BLOCK_ERRORS['account_locked']
                  else "Facebook asked to log in or verify this account.")
        return attention(reason, checkpoint)

    if hold:
        result.update(stage="on_hold", held_since=hold["since"], hold_note=note,
                      reason=f"On hold{': ' + note if note else ''}. Nothing automatic runs on it.")
        return result
    # Showing the personal profile instead of the Page is fine and needs no attention.
    window = account_hold.restart(config, now)
    if window:
        visited = account_hold.visited_since(entries, window["since"])
        result.update(stage="warming_up" if growth != "new" else "new", until=window["until"].isoformat(),
                      daily_limit=min(limit, DAILY_POST_LIMITS["warming_up"]),
                      proxy_restart={"since": window["since"].isoformat(), "until": window["until"].isoformat(),
                                     "visited": visited, "to": window.get("to"),
                                     "travel_until": window["travel_until"].isoformat() if window.get("travel_until") else None,
                                     "travel_hours": window.get("travel_hours"), "rest_hours": window.get("rest_hours"),
                                     "last_active": window["last_active"].isoformat() if window.get("last_active") else None},
                      reason=(f"New proxy: travelling{' to ' + window['to'] if window.get('to') else ''}. Nothing runs until "
                              "the trip is over." if window.get("travel_until") else "New proxy: restarting gently. " + (
                          "The first visit from the new IP went fine." if visited
                          else "Posts wait for one warming visit from the new IP while Auto warming is on.")))
        limit = result["daily_limit"]

    pushback = next((entry for entry in reversed(entries)
                     if any(marker in entry.get("error", "").lower() for marker in PUSHBACK_MARKERS)), None)
    if pushback:
        until = _parse(pushback["at"]) + timedelta(hours=PUSHBACK_REST_HOURS)
        if until > now:
            result.update(stage="resting", until=until.isoformat(), evidence=_evidence(pushback),
                          reason="Facebook refused a recent action, so this account rests for a few days.")
            return result
    if limit and posts_today >= limit:
        result.update(stage="resting", until=tomorrow.isoformat(),
                      reason=f"Today's suggested limit of {limit} posts is reached.")
    return result


def _profile_configs() -> dict[str, dict]:
    configs = {}
    # One read for every account; inventory() skips unreadable ones like the old loop did.
    for _profile_dir, config in account_store.inventory(PROFILES_DIR):
        if isinstance(config, dict) and config.get("id"):
            configs[config["id"]] = config
    return configs


def all_health(queue: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    history = sync_history(queue, now)
    return {profile_id: compute(config, entries_for(history, profile_id), now)
            for profile_id, config in _profile_configs().items()}
