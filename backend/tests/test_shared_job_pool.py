"""Preparing and posting draw from one pool of job slots."""

from backend.services.queue_scheduler import (
    DEFAULT_SCHEDULER_CONFIG,
    can_acquire_scheduler_slot,
    scheduler_snapshot,
    preparation_has_room,
)

NOW = 1_000_000.0


def lease(profile_id, kind, workload="post"):
    return {"lease_id": f"{profile_id}-{kind}", "profile_id": profile_id, "kind": kind,
            "workload": workload, "expires_at": "2999-01-01T00:00:00+00:00"}


def config(limit, **extra):
    return {**DEFAULT_SCHEDULER_CONFIG, "max_publishers": limit, "max_post_publishers": limit,
            "max_live_publishers": limit, "max_preparers": limit,
            "max_total_automation_tasks": limit, "max_active_profile_containers": limit, **extra}


def test_prepared_account_posts_while_another_account_posts():
    # Limit 2: A is posting. B finished preparing and holds no lease, so it
    # takes the second slot right away instead of waiting for A.
    result = can_acquire_scheduler_slot({}, [lease("A", "publisher")], "publisher", "B", config(2), NOW)
    assert result["allowed"] is True


def test_two_accounts_may_post_at_once_with_limit_two():
    leases = [lease("A", "publisher"), lease("B", "publisher")]
    assert can_acquire_scheduler_slot({}, leases, "preparer", "C", config(2), NOW)["reason"] == "total_capacity_reached"
    assert can_acquire_scheduler_slot({}, leases[:1], "preparer", "C", config(2), NOW)["allowed"] is True


def test_custom_post_cap_still_limits_the_posting_step():
    cfg = config(4, max_post_publishers=1)
    leases = [lease("A", "publisher")]
    assert can_acquire_scheduler_slot({}, leases, "publisher", "B", cfg, NOW)["reason"] == "posts_capacity_reached"
    assert can_acquire_scheduler_slot({}, leases, "publisher", "B", cfg, NOW, workload="live")["allowed"] is True


def test_preparation_waits_when_it_would_have_no_posting_slot():
    cfg = config(2)
    assert preparation_has_room(0, 1, cfg) is True    # one posting, one free slot
    assert preparation_has_room(1, 1, cfg) is False   # a prepared account already claims that slot
    assert preparation_has_room(0, 0, config(4, max_post_publishers=1)) is True
    assert preparation_has_room(1, 0, config(4, max_post_publishers=1)) is False


def phone_lease(profile_id, kind="publisher"):
    return {**lease(profile_id, kind), "device": "phone"}


def test_phone_jobs_take_none_of_the_pc_slots():
    # Limit 2, two phones posting: PC browsers still fill both slots.
    cfg = config(2)
    leases = [phone_lease("P1"), phone_lease("P2"), lease("A", "publisher")]
    snapshot = scheduler_snapshot({}, leases, cfg, NOW)
    assert snapshot["active"] == {"publishers": 1, "posts": 1, "live": 0, "preparers": 0, "total": 1, "phones": 2}
    assert snapshot["available"]["posts"] == 1
    assert can_acquire_scheduler_slot({}, leases, "publisher", "B", cfg, NOW)["allowed"] is True
    full = leases + [lease("B", "publisher")]
    assert can_acquire_scheduler_slot({}, full, "publisher", "C", cfg, NOW)["reason"] == "total_capacity_reached"


def test_a_phone_job_starts_with_the_pc_full_but_not_twice_for_one_account():
    cfg = config(1)
    leases = [lease("A", "publisher"), phone_lease("P1")]
    assert can_acquire_scheduler_slot({}, leases, "publisher", "P2", cfg, NOW, device="phone")["allowed"] is True
    assert can_acquire_scheduler_slot({}, leases, "publisher", "P1", cfg, NOW, device="phone")["reason"] == "profile_busy"


def test_a_claimed_phone_lease_says_it_is_a_phone():
    from backend.services.queue_scheduler import claim_execution_lease
    execution = {"execution_id": "e1", "profile_id": "P1", "status": "pending"}
    claim = claim_execution_lease({}, execution, "lease-1", "owner", config=config(1),
                                  additional_leases=[lease("A", "publisher")], now_ms=NOW, device="phone")
    assert claim["claimed"] and execution["scheduler_lease"]["device"] == "phone"


def phone_lease(profile_id):
    return {**lease(profile_id, "publisher"), "device": "phone"}


def test_phone_jobs_count_toward_the_cpu_cap():
    # Phones take no PC slot, but each runs OCR on this PC: 7 phones fill a cap of 7.
    phones = [phone_lease(f"P{i}") for i in range(7)]
    cfg = config(7, max_cpu_jobs=7)
    assert can_acquire_scheduler_slot({}, phones, "publisher", "Q", cfg, NOW, device="phone")["reason"] == "cpu_capacity_reached"
    assert can_acquire_scheduler_slot({}, phones, "publisher", "B", cfg, NOW)["reason"] == "cpu_capacity_reached"
    assert can_acquire_scheduler_slot({}, phones[:6], "publisher", "Q", cfg, NOW, device="phone")["allowed"] is True


def test_phones_still_take_no_pc_slot_under_the_cpu_cap():
    cfg = config(1, max_cpu_jobs=7)
    leases = [lease("A", "publisher"), phone_lease("P1")]
    assert can_acquire_scheduler_slot({}, leases, "publisher", "P2", cfg, NOW, device="phone")["allowed"] is True
