"""When each waiting queue item is expected to start, and what it is waiting for.

This walks the same gates as the dispatcher (ordered_due_executions and the batch iteration
order) but looks ahead instead of answering "now or not": the scheduled start, an account
travelling or resting after a proxy change, its waking hours, and the rest between its posts.
It is an estimate for people. The dispatcher alone decides when an item starts.
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend.services import account_hold, active_hours, posting_plan
from backend.services.network_recovery import retry_admitted
from backend.services.profile_pipeline import batch_iteration_availability, batch_timing, execution_start_ms


def _iso(ms: float | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat() if ms else None


def _zone_name(config: dict) -> str | None:
    zone = active_hours.account_zone(config)
    return getattr(zone, "key", None)


def explain(queue: dict | None, now_ms: float, busy: bool = False, available: dict | None = None) -> dict:
    """{execution_id: {expected_start_at, wait_reason, account_timezone, awake_hours}} for waiting items.

    `busy` says whether the scheduler has no free slot, so an item that is due waits for one.
    `available` is the scheduler snapshot's free slots by kind; with it, a due item also waits when
    the kind of slot it needs (posting, Live or preparing) is full though others are free.
    Reasons: scheduled, planned, replanning, active_hours, active_hours_limit, travelling, on_hold, waiting_for_visit,
    previous_post, rest_between_posts, network_recovery, waiting_for_slot, waiting_for_phone, starting, prepared,
    waiting_for_pc, paused, phone_rooted, phone_offline, phone_starting. `waiting_for_phone` and `waiting_for_pc` items also carry
    `jobs_ahead`: the due jobs that start before this one on the same phone or on this PC.
    """
    configs: dict = {}
    loaded: list = []

    def history():
        if not loaded:
            from backend.services.account_health import _load_history
            loaded.append(_load_history())
        return loaded[0]

    result = {}
    phone_due: dict[str, list] = {}
    pc_due: list = []
    pc_prepared = 0
    for batch in (queue or {}).get("daily_batches", []):
        batch_start_ms, ranks, gap_ms = batch_timing(batch)
        for post in batch.get("posts", []):
            for execution in post.get("executions", []):
                status = execution.get("status")
                if status not in ("pending", "ready"):
                    continue
                config = active_hours._profile_config(execution.get("profile_id", ""), configs)
                hours = active_hours.waking_hours(config)
                info = {"account_timezone": _zone_name(config),
                        "awake_hours": [hours[0], (hours[0] + hours[1]) % 24] if hours else None}
                serial = _phone_serial(config)
                # A phone job takes no PC slot; it waits only for its own phone (below).
                item_busy = not serial and (busy or (available is not None and not _slot_free(available, post, execution)))
                result[execution["execution_id"]] = info | _one(batch, post, execution, config, now_ms, item_busy,
                                                                 batch_start_ms, ranks, gap_ms, history, queue)
                reason = result[execution["execution_id"]]["wait_reason"]
                if not serial and reason == "prepared":
                    pc_prepared += 1
                if reason in ("starting", "waiting_for_slot"):
                    due_ms = execution_start_ms(batch, execution, batch_start_ms, ranks, gap_ms)
                    entry = (bool(execution.get("auto_warming")), due_ms, execution["execution_id"])
                    if serial:
                        phone_due.setdefault(serial, []).append(entry)
                    elif post.get("type") not in ("live", "warming"):
                        # Live and warming visits draw from their own caps, not the post line.
                        pc_due.append(entry)
    _queue_on_phones(result, phone_due, now_ms)
    free = (0 if busy else 1) if available is None else max(0, min(available.get("total", 1), available.get("posts", 1)))
    _queue_on_pc(result, pc_due, now_ms, free, pc_prepared)
    return result


# Roughly how often this PC starts its next queued job when its slots are full: one finishes,
# or a browser start waits its turn behind the spacing between container starts.
PC_START_MS = 2 * 60 * 1000


def _queue_on_pc(result: dict, items: list, now_ms: float, free: int, prepared: int) -> None:
    """Due PC items start in the dispatcher's order (prepared accounts first, then posts before
    auto warming visits, earliest due first) as slots free up. The first `free` start now; each
    later one waits about PC_START_MS per place in line."""
    free = max(0, free - prepared)
    for index, (_, _, execution_id) in enumerate(sorted(items)):
        ahead = prepared + index
        if index < free:
            continue
        result[execution_id].update({"expected_start_at": _iso(now_ms + (index - free + 1) * PC_START_MS),
                                     "wait_reason": "waiting_for_pc", "jobs_ahead": ahead})


def _slot_free(available: dict, post: dict, execution: dict) -> bool:
    """Whether the slot this item needs is free, as the dispatcher picks it: a warming visit takes a
    preparer slot; a post that still prepares does too, but only while the post cap has room for it
    (preparation_has_room); any other post takes a publisher slot of its kind."""
    if available.get("total", 1) <= 0:
        return False
    if post.get("type") == "warming":
        return available.get("preparers", 1) > 0
    if (execution.get("status") == "pending" and (execution.get("preparation_mode") or "off") != "off"
            and execution.get("preparation_status") == "pending"):
        return available.get("preparers", 1) > 0 and available.get("posts", 1) > 0
    workload = "live" if post.get("type") == "live" else "posts"
    return available.get("publishers", 1) > 0 and available.get(workload, 1) > 0


# A phone post or warming visit takes about this long, from claiming the phone to releasing it.
PHONE_JOB_MS = 4 * 60 * 1000


def _phone_serial(config: dict | None) -> str | None:
    runtime = (config or {}).get("runtime") or {}
    return runtime.get("device_serial") if runtime.get("kind") == "android_user" else None


def _queue_on_phones(result: dict, phone_due: dict, now_ms: float) -> None:
    """A phone runs one job at a time across its accounts, so due items on one phone start one
    after another: the first when the phone is free, each next one about PHONE_JOB_MS later.
    Order follows the dispatcher's: posts before auto warming visits, earliest due first."""
    from backend.services import android_jobs
    for serial, items in phone_due.items():
        try:
            busy = android_jobs.phone_busy(serial)
        except Exception:  # an estimate must not fail on a phone it cannot read
            busy = False
        for index, (_, _, execution_id) in enumerate(sorted(items)):
            ahead = index + (1 if busy else 0)
            if not ahead:
                continue
            result[execution_id].update({"expected_start_at": _iso(now_ms + ahead * PHONE_JOB_MS),
                                         "wait_reason": "waiting_for_phone", "jobs_ahead": ahead})


def _phone_rooted(config: dict | None) -> bool:
    runtime = (config or {}).get("runtime") or {}
    if runtime.get("kind") != "android_user" or not runtime.get("device_serial"):
        return False
    from backend.services import android_devices
    return android_devices.phone_rooted(runtime["device_serial"])


def _phone_offline(config: dict | None) -> bool:
    runtime = (config or {}).get("runtime") or {}
    if runtime.get("kind") != "android_user" or not runtime.get("device_serial"):
        return False
    from backend.services import android_devices
    return android_devices.phone_offline(runtime["device_serial"])


def _phone_starting(config: dict | None) -> bool:
    runtime = (config or {}).get("runtime") or {}
    if runtime.get("kind") != "android_user" or not runtime.get("device_serial"):
        return False
    from backend.services import android_devices
    return android_devices.phone_starting(runtime["device_serial"])


def _one(batch, post, execution, config, now_ms, busy, batch_start_ms, ranks, gap_ms, history, queue=None) -> dict:
    if batch.get("paused"):
        return {"expected_start_at": None, "wait_reason": "paused"}
    if execution.get("status") == "ready":
        return {"expected_start_at": _iso(now_ms), "wait_reason": "prepared"}
    if not retry_admitted(execution, now_ms / 1000):
        return {"expected_start_at": None, "wait_reason": "network_recovery"}

    auto = posting_plan.is_auto(batch) and post.get("type") != "warming"
    due_ms = execution_start_ms(batch, execution, batch_start_ms, ranks, gap_ms)
    at = max(now_ms, due_ms)
    reason = ("planned" if auto else "scheduled") if due_ms > now_ms else None

    # An account on hold waits for a person; one travelling waits until it arrives.
    if account_hold.on_hold(config):
        return {"expected_start_at": None, "wait_reason": "on_hold"}
    # No Android user is used while its phone's ADB runs as root: posts and warming wait for it.
    if due_ms <= now_ms and _phone_rooted(config):
        return {"expected_start_at": None, "wait_reason": "phone_rooted"}
    if due_ms <= now_ms and _phone_offline(config):
        return {"expected_start_at": None, "wait_reason": "phone_offline"}
    if due_ms <= now_ms and _phone_starting(config):
        return {"expected_start_at": None, "wait_reason": "phone_starting"}
    now = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
    until = account_hold.travelling_until(config, now)
    if until and until.timestamp() * 1000 > at:
        at, reason = until.timestamp() * 1000, "travelling"
    if not account_hold.admits(execution, post, config, at, history) and not account_hold.is_paused(config, now):
        reason = "waiting_for_visit"

    if active_hours.applies(execution, batch, config, post) and (auto or at - due_ms < active_hours.MAX_HOLD_MS) \
            and not active_hours.within_active_hours(config, at):
        wake = active_hours.next_awake_ms(config, at)
        limit = float("inf") if auto else due_ms + active_hours.MAX_HOLD_MS
        at, reason = (wake, "active_hours") if wake <= limit else (limit, "active_hours_limit")
    # A planned item that is due but too close to another post, or over today's limit, gets a new time.
    if auto and at <= now_ms and not posting_plan.admits(execution, queue, config, now_ms):
        return {"expected_start_at": None, "wait_reason": "replanning"}

    order = batch_iteration_availability(batch, now_ms, target_execution=execution)
    if not order["allowed"]:
        if order.get("reason") == "batch_iteration_waiting_for_profiles":
            return {"expected_start_at": _iso(at), "wait_reason": "previous_post"}
        ready_at = order.get("ready_at_ms") or 0
        if ready_at > at:
            at, reason = ready_at, "rest_between_posts"

    if reason is None:
        reason = "waiting_for_slot" if busy else "starting"
    return {"expected_start_at": _iso(at), "wait_reason": reason}
