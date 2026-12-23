"""Phone runs that failed on a Facebook checkpoint before the runner knew that screen become auth-required."""
from unittest.mock import Mock

import pytest

from backend.services import automation_service as svc, queue_service
from backend.services.queue_safety import repair_phone_checkpoint_skip
from backend.tests.queue_fakes import patch_queue_loads

SCREEN = ("StepFailed: open facebook: could not reach the feed; screen shows ['4:08', 'facebook', "
          "\"Brenda Mary, confirm you're\", 'human to use your profile', 'Continue']")


def failed(execution_id="e1", at="2026-12-22T04:05:00+00:00", error=SCREEN, **extra):
    return {"execution_id": execution_id, "profile_id": "profile_300", "status": "failed_before_publish",
            "stage": "failed_before_publish", "ended_at": at, "error": error, **extra}


def test_a_checkpoint_split_over_two_lines_is_reclassified_once():
    execution = failed()
    assert repair_phone_checkpoint_skip(execution)
    assert execution["status"] == execution["stage"] == "skipped_auth_required"
    assert execution["error"].startswith("Facebook asked to log in or verify this account on the phone")
    assert "confirm you're" in execution["error"]
    assert not repair_phone_checkpoint_skip(execution)


@pytest.mark.parametrize("overrides", [
    {"error": "StepFailed: open facebook: could not reach the feed; screen shows ['Watch', 'Reels']"},
    {"error": "ValueError: This account's proxy timezone is unknown."},
    {"status": "uncertain"},
    {"ended_at": None},
    {"scheduler_lease": {"lease_id": "live"}},
    {"cloud_attempt_id": "remote"},
    {"publish_tapped_at": "2026-12-22T04:04:00+00:00"},
])
def test_other_failures_and_live_or_tapped_attempts_stay_as_they_are(overrides):
    execution = failed(**overrides)
    before = dict(execution)
    assert not repair_phone_checkpoint_skip(execution)
    assert execution == before


@pytest.fixture
def queue(tmp_path, monkeypatch):
    def load(*executions):
        data = {"daily_batches": [{"posts": [{"type": "warming", "executions": list(executions)}]}]}
        assert queue_service.save_posting_queue(data)
    monkeypatch.setattr(queue_service, "QUEUE_FILE", tmp_path / "queue.json")
    patch_queue_loads(monkeypatch, svc, queue_service.load_posting_queue)
    monkeypatch.setattr(svc, "save_posting_queue", queue_service.save_posting_queue)
    monkeypatch.setattr(svc, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(svc, "active_automation_tasks", {})
    monkeypatch.setattr(svc, "_full_recovery_done", False)
    monkeypatch.setattr(svc.lifecycle, "snapshot", lambda: {})
    monkeypatch.setattr(svc, "get_container_status", Mock(return_value="running"))
    held = []
    monkeypatch.setattr(svc.android_jobs, "put_on_hold", lambda pid, note: held.append(pid))
    return load, held


def statuses():
    queue = queue_service.load_posting_queue()
    return [ex["status"] for batch in queue["daily_batches"] for post in batch["posts"] for ex in post["executions"]]


def test_startup_recovery_reclassifies_and_holds_the_account(queue):
    load, held = queue
    load(failed("e1"), failed("e2", at="2026-12-22T05:43:00+00:00"))
    svc.recover_stale_queue_executions()
    assert statuses() == ["skipped_auth_required", "skipped_auth_required"]
    assert held == ["profile_300"]


def test_a_later_good_run_reclassifies_without_holding(queue):
    load, held = queue
    load(failed("e1"), dict(failed("e2", at="2026-12-22T06:00:00+00:00"), status="completed", error=None))
    svc.recover_stale_queue_executions()
    assert statuses() == ["skipped_auth_required", "completed"]
    assert held == []
