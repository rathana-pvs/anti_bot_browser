"""Automatic warming: short read-only visits that keep accounts active.

One switch per device: This PC (its browser accounts) and each phone. Every
account on a device that is on may get visits; `tick` runs once a minute and
starts at most one visit, for the account that needs it most, and only with spare capacity:
posts due soon keep their slots, a busy machine starts nothing, and a running
visit gives way to a post (see `yield_for_post`).

Visits are ordinary `warming` queue items in one system batch per day, kept at
the end of the queue, so the dispatcher, slots, evidence and account history
treat them like any other warm-up. Turning a device off stops new visits there
and cancels its unstarted ones; a visit already running finishes by itself.
"""

import asyncio
import json
import random
import time
from datetime import datetime, timezone

from backend.config import DATA_DIR, PROFILES_DIR
from backend.services import account_health, account_hold, active_hours, facebook_page
from backend.services.profile_service import atomic_write_json
from backend.stores import accounts as account_store

AUTO_BATCH_PREFIX = "auto_warming_"
YIELD_FILE = DATA_DIR / "resources" / "yield.json"

STAGE_WEIGHT = {"new": 3.0, "warming_up": 2.0, "ready": 1.0, "resting": 0.5}
DAILY_VISIT_CAP = {"new": 4, "warming_up": 3, "ready": 2, "resting": 1}
VISIT_SECONDS = {"new": (180, 360), "warming_up": (150, 300), "ready": (90, 240), "resting": (60, 120)}

MINUTE_MS = 60_000
GAP_AFTER_VISIT_MS = 90 * MINUTE_MS
GAP_AFTER_POST_MS = 30 * MINUTE_MS
POST_RESERVE_MS = 15 * MINUTE_MS
WARMUP_WINDOW_MS = (20 * MINUTE_MS, 60 * MINUTE_MS)
UNSTARTED_EXPIRY_MS = 30 * MINUTE_MS

ACTIVE_STATUSES = {"running", "preparing"}
WAITING_STATUSES = {"pending", "ready"}


def pc_enabled() -> bool:
    from backend.services.resource_service import settings_manager
    return settings_manager.auto_warming


def phone_of(config: dict) -> str | None:
    runtime = config.get("runtime") or {}
    return runtime.get("device_serial") if runtime.get("kind") == "android_user" else None


def enabled_for(config: dict) -> bool:
    """The account's device has Auto warming on: This PC for browser accounts, else its phone."""
    serial = phone_of(config)
    if serial is None:
        return pc_enabled()
    from backend.services import android_devices
    return android_devices.auto_warming_on(serial)


def enabled_for_profile(profile_id: str) -> bool:
    try:
        config = account_store.read(PROFILES_DIR / profile_id)
    except (OSError, ValueError):
        return False
    return isinstance(config, dict) and enabled_for(config)


def enabled() -> bool:
    """On for at least one device."""
    from backend.services import android_devices
    return pc_enabled() or any(phone["enabled"] for phone in android_devices.auto_warming_phones().values())


def is_auto_batch(batch: dict) -> bool:
    return str(batch.get("batch_id", "")).startswith(AUTO_BATCH_PREFIX)


def _ms(value) -> float:
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp() * 1000


def _executions(queue: dict):
    for batch in queue.get("daily_batches") or []:
        for post in batch.get("posts") or []:
            for execution in post.get("executions") or []:
                yield batch, post, execution


def persona_day(config: dict, now_ms: float) -> dict:
    """This person's habits for today: a rest day, and how often they open Facebook."""
    seed = config.get("behavior_seed") if isinstance(config.get("behavior_seed"), int) else hash(config.get("id", ""))
    day = datetime.fromtimestamp(now_ms / 1000, tz=active_hours.account_zone(config)).date().isoformat()
    habits = random.Random(f"auto-warming:{seed}")
    rest_rate, frequency = habits.uniform(0.08, 0.25), habits.uniform(0.7, 1.3)
    return {"rest_day": random.Random(f"auto-warming:{seed}:{day}").random() < rest_rate, "frequency": frequency}


def _local_day_start_ms(config: dict, now_ms: float) -> float:
    local = datetime.fromtimestamp(now_ms / 1000, tz=active_hours.account_zone(config))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000


def _needs_restart_visit(health: dict, pid: str) -> bool:
    restart = (health.get(pid) or {}).get("proxy_restart")
    return bool(restart) and not restart.get("visited")


def candidates(queue: dict, configs: dict, health: dict, history: dict, now_ms: float) -> list[dict]:
    """Accounts that may get a visit now, best first."""
    busy, next_post = set(), {}
    for batch, post, execution in _executions(queue):
        pid, status = execution.get("profile_id"), execution.get("status")
        if status in ACTIVE_STATUSES or (status in WAITING_STATUSES and is_auto_batch(batch)):
            busy.add(pid)
        elif status in WAITING_STATUSES:
            due = _ms(execution.get("scheduled_at"))
            next_post[pid] = min(next_post.get(pid, due), due)
    ranked = []
    for pid, config in configs.items():
        stage = (health.get(pid) or {}).get("stage")
        if stage not in STAGE_WEIGHT or pid in busy:
            continue
        if not enabled_for(config):
            continue
        phone = (config.get("runtime") or {}).get("kind") == "android_user"
        automation = config.get("automation") or {}
        # Phone accounts are created with automation marked unavailable; only another reason keeps them out.
        if automation.get("enabled") is False and automation.get("reason") != "android_automation_unavailable":
            continue
        if not active_hours.persona_hours_admit(config, now_ms):
            continue
        if account_hold.travelling_until(config, datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)):
            # Between places after a proxy change: no visit until the trip is over.
            continue
        network = config.get("network") or {}
        if phone and not network.get("proxy_id") and network.get("mode") != "direct":
            # A proxy account missing its proxy would use the phone's own internet; opening refuses it
            # anyway. A Direct account was created to use it.
            continue
        if phone:
            from backend.services import android_jobs
            if not android_jobs.can_take_auto_visit(config):
                continue
        habits = persona_day(config, now_ms)
        if habits["rest_day"]:
            continue
        entries = list((history.get(pid) or {}).values())
        day_start = _local_day_start_ms(config, now_ms)
        visits = [_ms(e["at"]) for e in entries if e.get("kind") == "warming" and e.get("status") == "completed"]
        posts = [_ms(e["at"]) for e in entries if e.get("kind") != "warming" and e.get("status") == "published"]
        visits_today = sum(1 for at in visits if at >= day_start)
        if visits_today >= DAILY_VISIT_CAP[stage]:
            continue
        if visits and now_ms - max(visits) < GAP_AFTER_VISIT_MS:
            continue
        # A phone visit can fail before it starts (proxy, Wi-Fi); it waits as long as after a good one.
        attempts = [_ms(e["at"]) for e in entries if e.get("kind") == "warming"] if phone else []
        if attempts and now_ms - max(attempts) < GAP_AFTER_VISIT_MS:
            continue
        if posts and now_ms - max(posts) < GAP_AFTER_POST_MS:
            continue
        until_post = next_post.get(pid, float("inf")) - now_ms
        # After a proxy change its posts wait for this visit, so they never block it.
        restart_visit = _needs_restart_visit(health, pid)
        if until_post < POST_RESERVE_MS and not restart_visit:
            continue
        last_seen = max([_ms(e["at"]) for e in entries] or [_ms(config.get("created_at")) or now_ms])
        quiet_hours = max(0.0, (now_ms - last_seen) / 3_600_000)
        posts_today = sum(1 for at in posts if at >= day_start)
        score = STAGE_WEIGHT[stage] * habits["frequency"] * (1 + min(quiet_hours, 12) / 4) / (1 + visits_today + posts_today / 2)
        reason = f"{stage.replace('_', ' ').capitalize()} account, quiet for {quiet_hours:.0f} h"
        if WARMUP_WINDOW_MS[0] <= until_post <= WARMUP_WINDOW_MS[1]:
            score += 2.0
            reason = f"Warm-up before its post in {until_post / MINUTE_MS:.0f} min"
        if restart_visit:
            # Its posts are waiting for this visit, so it goes first.
            score += 10.0
            reason = "First visit after a proxy change"
        choice = {"profile_id": pid, "stage": stage, "score": round(score, 3), "reason": reason}
        if facebook_page.needs_refresh(pid, datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)):
            # Starts on the account's own profile so the visit reads its page name and followers again.
            choice["read_profile"] = True
        ranked.append(choice)
    ranked.sort(key=lambda item: -item["score"])
    return ranked


def spare_capacity(queue: dict, leases: list, config: dict, now_ms: float, held: set | frozenset = frozenset()) -> bool:
    """A slot is free after keeping one for each post due in the next 15 minutes.

    Posts on `held` accounts wait for a visit, so they keep no slot.
    """
    from backend.services.queue_scheduler import scheduler_snapshot
    snapshot = scheduler_snapshot(queue, leases, config, now_ms)
    due_soon = sum(1 for batch, _post, execution in _executions(queue)
                   if not is_auto_batch(batch) and execution.get("status") in WAITING_STATUSES
                   and execution.get("profile_id") not in held
                   and _ms(execution.get("scheduled_at")) <= now_ms + POST_RESERVE_MS)
    return (snapshot["available"]["preparers"] > 0
            and snapshot["available"]["total"] - due_soon > 0)


def _visit_options(stage: str, rng: random.Random, read_profile: bool = False) -> dict:
    low, high = VISIT_SECONDS[stage]
    return {"auto": True, "max_seconds": rng.randint(low, high), "surface": "profile" if read_profile else "random"}


def add_visit(queue: dict, choice: dict, now: datetime, rng: random.Random) -> dict:
    """Append one visit to today's Auto warming batch and return its execution."""
    day = now.astimezone().date().isoformat()
    batch_id = f"{AUTO_BATCH_PREFIX}{day}"
    batches = queue.setdefault("daily_batches", [])
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        batch = {
            "batch_id": batch_id, "name": f"Auto warming · {day}", "created_at": now.isoformat(),
            "target_profiles": [], "profile_execution_order": [], "posting_order_per_profile": {},
            "schedule_window": {"start_now": True, "profile_stagger_seconds": 0, "batch_iteration_delay_seconds": 0,
                                "session_preparation_mode": "off", "execution_flow": "resource_bounded"},
            "posts": [],
        }
        # Kept last so it never changes the order of the user's own batches.
        batches.append(batch)
    pid = choice["profile_id"]
    if pid not in batch["target_profiles"]:
        batch["target_profiles"].append(pid)
        batch["profile_execution_order"].append(pid)
    index = len(batch["posts"])
    stamp = now.isoformat()
    execution = {
        "execution_id": f"exec_auto_{int(now.timestamp() * 1000)}_{index}",
        "profile_id": pid, "scheduled_at": stamp, "batch_iteration_index": index,
        "spun_caption": "", "status": "pending", "stage": "pending",
        "stage_history": [{"stage": "pending", "timestamp": stamp}],
        "preparation_mode": "off", "preparation_status": "not_requested",
        "retry_count": 0, "error": None, "published_at": None, "logs": [],
        "auto_warming": {"reason": choice["reason"], "score": choice["score"], "stage": choice["stage"]},
    }
    batch["posts"].append({
        "post_id": f"v_{index + 1}", "type": "warming", "media_file": "", "base_caption": "",
        "first_comment": None, "scrolls": 4, "warming_options": _visit_options(choice["stage"], rng, bool(choice.get("read_profile"))),
        "ai_spin": False, "executions": [execution],
    })
    return execution


def expire_unstarted(queue: dict, now_ms: float, *, all_pending: bool = False, switched_off=None) -> int:
    """Cancel visits that waited too long, every waiting one when switched off (`all_pending`), or
    those on an account whose device was switched off (`switched_off(profile_id)`). Running ones
    are left to finish."""
    expired = 0
    for batch, _post, execution in _executions(queue):
        if not is_auto_batch(batch) or execution.get("status") != "pending":
            continue
        off = all_pending or bool(switched_off and switched_off(execution.get("profile_id")))
        if off or now_ms - _ms(execution.get("scheduled_at")) >= UNSTARTED_EXPIRY_MS:
            execution.update(status="cancelled", stage="cancelled",
                             error="Auto warming switched off" if off else "No spare capacity in time; visit skipped")
            expired += 1
    return expired


def _profile_configs() -> dict:
    configs = {}
    for profile_dir in account_store.directories(PROFILES_DIR):
        try:
            config = account_store.read(profile_dir)
        except (OSError, ValueError):
            continue
        if isinstance(config, dict) and config.get("id"):
            configs[config["id"]] = config
    return configs


_last_choice: dict | None = None


def _visit_waiting(queue: dict) -> bool:
    # One visit starts at a time; running ones may continue side by side.
    return any(is_auto_batch(batch) and execution.get("status") in {"pending", "ready", "preparing"}
               for batch, _post, execution in _executions(queue))


def plan_once(now: datetime | None = None) -> dict | None:
    """Start at most one visit now; returns it, or None.

    Choosing reads every account and can take a while, so it works on a copy
    of the queue. The change itself is made on a fresh copy under the queue
    lock, after checking the choice again: writing back the old copy would undo
    whatever posting saved meanwhile (lease heartbeats, recoveries, deletions).
    """
    global _last_choice
    from backend.services.automation_service import active_in_memory_scheduler_leases
    from backend.services.docker_service import get_scheduler_config
    from backend.services.queue_service import _QUEUE_IO_LOCK, load_posting_queue, save_posting_queue

    now = now or datetime.now(timezone.utc)
    now_ms = now.timestamp() * 1000
    if not enabled():
        with _QUEUE_IO_LOCK:
            queue = load_posting_queue()
            if expire_unstarted(queue, now_ms, all_pending=True):
                save_posting_queue(queue)
        return None
    snapshot = load_posting_queue()
    # Kept current every tick: posts held after a proxy change wait for a visit to show up here.
    history = account_health.sync_history(snapshot, now)
    choice = None
    if not _visit_waiting(snapshot) and _machine_calm():
        configs = _profile_configs()
        health = {pid: account_health.compute(config, account_health.entries_for(history, pid), now)
                  for pid, config in configs.items()}
        held = {pid for pid in health if _needs_restart_visit(health, pid)}
        if spare_capacity(snapshot, active_in_memory_scheduler_leases(), get_scheduler_config(), now_ms, held):
            ranked = candidates(snapshot, configs, health, history, now_ms)
            choice = ranked[0] if ranked else None
    with _QUEUE_IO_LOCK:
        queue = load_posting_queue()
        changed = expire_unstarted(queue, now_ms, switched_off=lambda pid: not enabled_for_profile(pid)) > 0
        if choice is not None:
            pid = choice["profile_id"]
            # A post may have been claimed or added on this account since the copy was read.
            still_fits = (not _visit_waiting(queue)
                          and spare_capacity(queue, active_in_memory_scheduler_leases(), get_scheduler_config(),
                                             now_ms, held)
                          and any(item["profile_id"] == pid
                                  for item in candidates(queue, {pid: configs[pid]}, health, history, now_ms)))
            if still_fits:
                add_visit(queue, choice, now, random.Random())
                changed = True
                _last_choice = {**choice, "at": now.isoformat()}
            else:
                choice = None
        if changed:
            save_posting_queue(queue)
    return choice


def _machine_calm() -> bool:
    from backend.services import adaptive_runtime
    if not adaptive_runtime.adaptive_enabled():
        return True
    return adaptive_runtime.current_decision().state == "calm"


async def tick():
    try:
        # Off the event loop: reading every account must not hold up running posts.
        choice = await asyncio.to_thread(plan_once)
    except Exception as error:
        print(f"Auto warming error: {error}")
        return
    if choice:
        from backend.services.automation_service import dispatch_pending_queue
        await dispatch_pending_queue()


# Giving way to posts ------------------------------------------------------

def read_yields() -> dict:
    try:
        value = json.loads(YIELD_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    profiles = value.get("profiles") if isinstance(value, dict) else None
    return profiles if isinstance(profiles, dict) else {}


def _write_yields(profiles: dict) -> None:
    try:
        atomic_write_json(YIELD_FILE, {"updated_at": time.time(), "profiles": profiles})
    except OSError:
        pass


def request_yield(profile_id: str, reason: str, handoff_to: str | None = None) -> None:
    """Ask the running visit on this account to end at its next safe point."""
    profiles = read_yields()
    profiles[profile_id] = {"reason": reason, "handoff_to": handoff_to, "at": time.time()}
    _write_yields(profiles)


def clear_yield(profile_id: str) -> dict | None:
    profiles = read_yields()
    request = profiles.pop(profile_id, None)
    if request is not None:
        _write_yields(profiles)
    return request


def running_visits(queue: dict) -> list[dict]:
    return [execution for batch, _post, execution in _executions(queue)
            if is_auto_batch(batch) and execution.get("status") in ACTIVE_STATUSES]


def yield_for_post(queue: dict, execution: dict) -> bool:
    """Make room for a post that could not start; returns whether a visit was asked to end.

    A visit on the post's own account ends and hands its open browser to the
    post. Otherwise the running visit with the lowest score gives up its slot.
    """
    visits = running_visits(queue)
    if not visits:
        return False
    pid = execution.get("profile_id")
    own = next((visit for visit in visits if visit.get("profile_id") == pid), None)
    if own is not None:
        if pid not in read_yields():
            request_yield(pid, "own_post", handoff_to=execution.get("execution_id"))
        return True
    if any(visit.get("profile_id") in read_yields() for visit in visits):
        return True  # one is already ending
    lowest = min(visits, key=lambda visit: (visit.get("auto_warming") or {}).get("score", 0))
    request_yield(lowest["profile_id"], "post_needs_slot")
    return True


def yield_phone_for_post(queue: dict, serial: str) -> bool:
    """A phone runs one job at a time, so its running visit ends for work on any of its accounts.
    No browser stays open to hand over: the post starts from the launcher."""
    from backend.services import android_jobs
    asked = False
    for visit in running_visits(queue):
        pid = visit.get("profile_id")
        phone = android_jobs.phone_of(pid)
        if phone and phone.get("device_serial") == serial:
            if pid not in read_yields():
                request_yield(pid, "post_needs_phone")
            asked = True
    return asked


PC_DEVICE = "pc"


def summary() -> dict:
    """Today's visits overall and per device ("pc" or a phone serial)."""
    from backend.services import android_devices
    from backend.services.queue_service import load_posting_queue
    queue = load_posting_queue()
    today = datetime.now().astimezone().date().isoformat()
    visits = [execution for batch, _post, execution in _executions(queue)
              if batch.get("batch_id") == f"{AUTO_BATCH_PREFIX}{today}"]
    device_of = {pid: android_devices.canonical_serial(phone_of(config)) if phone_of(config) else PC_DEVICE
                 for pid, config in _profile_configs().items()}
    devices = {PC_DEVICE: {"device": PC_DEVICE, "label": "This PC", "enabled": pc_enabled()}}
    devices.update({serial: {"device": serial, **phone} for serial, phone in android_devices.auto_warming_phones().items()})
    for device in devices.values():
        device.update(accounts=0, visits_today=0, running=[])
    for device in device_of.values():
        if device in devices:
            devices[device]["accounts"] += 1
    for execution in visits:
        device = devices.get(device_of.get(execution.get("profile_id")))
        if device is None:
            continue
        if execution.get("status") == "completed":
            device["visits_today"] += 1
        elif execution.get("status") in ACTIVE_STATUSES:
            device["running"].append(execution.get("profile_id"))
    return {
        "enabled": any(device["enabled"] for device in devices.values()),
        "visits_today": sum(1 for execution in visits if execution.get("status") == "completed"),
        "running": [execution.get("profile_id") for execution in visits if execution.get("status") in ACTIVE_STATUSES],
        "last_choice": _last_choice,
        "devices": list(devices.values()),
    }
