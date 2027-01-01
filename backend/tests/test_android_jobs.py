"""Queue jobs on phones: one job per phone, the publish rules, and the first comment in the same job."""
import asyncio
import copy
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from backend.config import AUTOMATION_RUNNER, automation_runner
from backend.services import queue_scheduler, android_devices, android_jobs, automation_service
from backend.services import container_lifecycle as lifecycle
from backend.tests.queue_fakes import patch_queue_loads

SERIAL, USER = "PIXEL", 11
RUNTIME = {"kind": "android_user", "device_serial": SERIAL, "android_user_id": USER}


def test_phone_runner_is_found_next_to_the_automation_runner():
    assert android_jobs.PHONE_RUNNER == AUTOMATION_RUNNER.with_name("phone_runner.py")
    assert android_jobs.PHONE_RUNNER.is_file()


def test_installed_build_uses_the_runner_folder_outside_its_temporary_bundle(tmp_path):
    # An installed backend has no automation folder inside its temporary bundle.
    runtime = tmp_path / "runtime" / "automation"
    runtime.mkdir(parents=True)
    (runtime / "runner.py").write_text("")
    runner = automation_runner(tmp_path / "_MEI_bundle", tmp_path / "runtime")
    assert runner.with_name("phone_runner.py") == runtime / "phone_runner.py"


@pytest.fixture
def world(monkeypatch, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "a.png").write_bytes(b"png")
    (media / "clip.mp4").write_bytes(b"mp4")
    profiles = tmp_path / "profiles"
    (profiles / "phone_1").mkdir(parents=True)
    (profiles / "phone_1" / "config.json").write_text(json.dumps({"runtime": RUNTIME, "account": {}}))
    state = {"queue": {"daily_batches": [{"batch_id": "b1", "posts": [
        {"type": "photo", "media_file": "a.png", "base_caption": "Morning coffee", "first_comment": "First!",
         "executions": [{"execution_id": "e1", "profile_id": "phone_1", "status": "running", "stage": "running",
                         "spun_caption": "Morning coffee", "stage_history": [],
                         "scheduler_lease": {"lease_id": "L1"}}]}]}]},
             "runs": [], "opened": []}
    monkeypatch.setattr(android_jobs, "SHARED_MEDIA_DIR", media)
    monkeypatch.setattr(android_jobs, "PROFILES_DIR", profiles)
    patch_queue_loads(monkeypatch, android_jobs, lambda: copy.deepcopy(state["queue"]))
    monkeypatch.setattr(android_jobs, "save_posting_queue", lambda q: state.update(queue=copy.deepcopy(q)) or True)
    monkeypatch.setattr(android_jobs, "persist_queue_execution_stage",
                        lambda eid, stage, at, lease: state.setdefault("stages", []).append(stage))
    monkeypatch.setattr(android_jobs, "phone_of", lambda pid: RUNTIME if pid == "phone_1" else None)
    monkeypatch.setattr(android_jobs.android_network, "open_account",
                        lambda pid, job=False: state["opened"].append((pid, job)) or {"ready": True})

    async def no_dispatch(delay_ms=100):
        return None
    monkeypatch.setattr(automation_service, "_delayed_dispatch", no_dispatch)
    monkeypatch.setattr(android_jobs, "_last_post_at", {})
    monkeypatch.setattr(lifecycle, "OWNERS_FILE", tmp_path / "owners.json")
    monkeypatch.setattr(lifecycle, "LOCK_FILE", tmp_path / "owners.lock")
    automation_service.active_automation_tasks.pop("phone_1", None)
    return state


def runner(monkeypatch, state, events, result):
    async def fake(args, record, on_event, hold=None):
        state["runs"].append(args)
        state.setdefault("holds", []).append(hold)
        for event in events:
            on_event(event)
        record["exit_code"] = 0 if result.get("status") == "published" else 1
        return result
    monkeypatch.setattr(android_jobs, "_run_runner", fake)


def claim(state):
    execution = state["queue"]["daily_batches"][0]["posts"][0]["executions"][0]
    post = state["queue"]["daily_batches"][0]["posts"][0]
    return {"targetExec": execution, "targetPost": post, "leaseId": "L1", "lease": {"lease_id": "L1"}}


def execution(state):
    return state["queue"]["daily_batches"][0]["posts"][0]["executions"][0]


def test_unsupported_jobs_are_named():
    assert "not available on phones" in android_jobs.unsupported_reason({"type": "live", "media_file": "x.mp4"})
    assert "not available on phones" in android_jobs.unsupported_reason({"type": "warming", "warming_options": {"check": True}})
    assert android_jobs.unsupported_reason({"type": "warming"}) is None


def test_media_must_suit_the_kind(world):
    assert android_jobs.unsupported_reason({"type": "photo", "media_file": "a.png"}) is None
    assert android_jobs.unsupported_reason({"type": "reel", "media_file": "clip.mp4"}) is None
    assert "MP4" in android_jobs.unsupported_reason({"type": "reel", "media_file": "a.png"})
    assert "JPEG or PNG" in android_jobs.unsupported_reason({"type": "photo", "media_file": "clip.mp4"})
    assert "media library" in android_jobs.unsupported_reason({"type": "photo", "media_file": "../secret.png"})


def test_phone_accounts_are_accepted_by_the_queue():
    config = {"runtime": RUNTIME, "automation": {"enabled": False, "reason": android_devices.AUTOMATION_UNAVAILABLE}}
    assert android_jobs.accepts_automation(config)
    assert not android_jobs.accepts_automation({"automation": {"enabled": False, "reason": "manual_control_only"}})


def test_the_post_and_its_comment_finish_in_one_job(world, monkeypatch):
    """The account finishes its whole task before the phone goes to another account."""
    runner(monkeypatch, world, [{"event": "about_to_publish"}, {"event": "published"}, {"event": "about_to_comment"}],
           {"status": "published", "comment": "posted"})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert result == {"success": True, "status": "published"}
    assert ex["status"] == "published" and ex["first_comment_status"] == "submitted_verified"
    assert ex["publish_tapped_at"] and ex["first_comment_verified_at"] and "phone_comment_due_at" not in ex
    assert world["stages"] == ["publish_clicked"]
    assert world["opened"] == [("phone_1", True)]
    args = world["runs"][0]
    assert args[args.index("--task") + 1] == "photo" and "--comment-later" not in args
    assert args[args.index("--comment") + 1] == "First!"
    assert android_devices.job_on(SERIAL) is None  # released
    assert android_jobs.due_comments(world["queue"], time.time()) == []  # no follow-up


def test_a_post_on_the_personal_profile_is_skipped_not_retried(world, monkeypatch):
    runner(monkeypatch, world, [], {"status": "skipped_personal_profile",
                                    "reason": "Facebook is on the personal profile, not a Page, so nothing was posted."})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert result["status"] == "skipped_personal_profile" and ex["status"] == "skipped_personal_profile"
    assert "personal profile" in ex["error"]
    assert ex["status"] not in queue_scheduler.RUNNABLE_STATUSES


@pytest.mark.parametrize("comment, sent, status", [
    ("skipped", False, "failed_input_not_found"),  # the post was not found: Retry is offered
    ("uncertain", True, "submitted_unverified"),
    ("blocked", True, "submitted_unverified"),
    ("blocked", False, "failed_input_not_found"),
])
def test_a_comment_that_does_not_go_well_never_touches_the_published_post(world, monkeypatch, comment, sent, status):
    events = [{"event": "about_to_publish"}, {"event": "published"}] + ([{"event": "about_to_comment"}] if sent else [])
    runner(monkeypatch, world, events, {"status": "published", "comment": comment, "comment_reason": "why",
                                        "account_blocked": comment == "blocked"})
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert ex["status"] == "published" and ex["first_comment_status"] == status and ex["first_comment_note"] == "why"
    assert bool(ex.get("first_comment_verified_at")) is False


def test_a_post_without_a_comment_records_no_comment_state(world, monkeypatch):
    world["queue"]["daily_batches"][0]["posts"][0]["first_comment"] = ""
    runner(monkeypatch, world, [{"event": "about_to_publish"}, {"event": "published"}],
           {"status": "published", "comment": "not_requested"})
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert "first_comment_status" not in execution(world)


@pytest.mark.parametrize("events, status", [
    ([{"event": "about_to_publish"}, {"event": "published"}], "phone_pending"),
    ([{"event": "about_to_publish"}, {"event": "published"}, {"event": "about_to_comment"}], "submitted_unverified"),
])
def test_a_runner_that_dies_during_the_comment_keeps_the_post_published(world, monkeypatch, events, status):
    runner(monkeypatch, world, events, {})
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert ex["status"] == "published" and ex["first_comment_status"] == status


def test_the_comment_is_due_as_soon_as_the_post_is_confirmed(world, monkeypatch):
    """No gap in which another account's post could take the phone first."""
    runner(monkeypatch, world, [{"event": "about_to_publish"}, {"event": "published"}],
           {"status": "published", "comment": "pending"})
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    due = android_jobs.due_comments(world["queue"], time.time())
    assert [ex["execution_id"] for ex, _ in due] == [execution(world)["execution_id"]]


def test_a_stop_after_the_publish_tap_is_uncertain_never_failed(world, monkeypatch):
    runner(monkeypatch, world, [{"event": "about_to_publish"}], {})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert result["status"] == "uncertain"
    assert execution(world).get("retry_count") is None


def test_failure_before_the_tap_counts_a_retry(world, monkeypatch):
    runner(monkeypatch, world, [], {"status": "failed", "reason": "composer: Gallery not found"})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert result["status"] == "failed_before_publish"
    assert execution(world)["retry_count"] == 1
    assert execution(world)["error"] == "composer: Gallery not found"


def test_logged_out_puts_the_account_on_hold(world, monkeypatch, tmp_path):
    runner(monkeypatch, world, [], {"status": "blocked", "reason": "Facebook shows its login screen"})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert result["status"] == "skipped_auth_required"
    assert execution(world)["error"].startswith(android_jobs.PHONE_BLOCKED_ERROR)
    config = json.loads((tmp_path / "profiles" / "phone_1" / "config.json").read_text())
    assert config["account"]["on_hold"]["since"]
    first = config["account"]["on_hold"]
    android_jobs.put_on_hold("phone_1", "another note")
    config = json.loads((tmp_path / "profiles" / "phone_1" / "config.json").read_text())
    assert config["account"]["on_hold"] == first  # an existing hold is kept as it is


def test_phone_not_ready_fails_before_publish_without_running(world, monkeypatch):
    monkeypatch.setattr(android_jobs.android_network, "open_account",
                        lambda pid, job=False: {"ready": False, "reason": "proxy check failed"})
    runner(monkeypatch, world, [], {"status": "published"})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert result["status"] == "failed_before_publish"
    assert world["runs"] == []


def test_a_busy_phone_sends_the_job_back_to_pending(world, monkeypatch):
    runner(monkeypatch, world, [], {"status": "published"})
    android_devices.hold_for_job(SERIAL, "post:other")
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert result["status"] == "deferred"
    assert execution(world)["status"] == "pending"
    assert world["runs"] == []


def test_manual_switches_wait_for_the_queued_job(world):
    android_devices.hold_for_job(SERIAL, "post:e1")
    with pytest.raises(android_devices.AdbError):
        with android_devices.phone_lock(SERIAL):
            pass
    with android_devices.phone_lock(SERIAL, job=True):
        pass


def _published(world, tapped_seconds_ago=40):
    ex = execution(world)
    tapped = datetime.now(timezone.utc) - timedelta(seconds=tapped_seconds_ago)
    ex.update(status="published", first_comment_status="phone_pending", scheduler_lease=None,
              publish_tapped_at=tapped.isoformat(), phone_comment_due_at=tapped.isoformat())


def test_due_comment_runs_with_its_publish_time(world, monkeypatch):
    _published(world)
    runner(monkeypatch, world, [{"event": "about_to_comment"}], {"status": "published", "comment": "posted"})

    async def go():
        assert android_jobs.dispatch_comments(set()) == ["e1"]
        await asyncio.sleep(0.05)
    asyncio.run(go())
    args = world["runs"][0]
    assert args[args.index("--task") + 1] == "comment"
    assert 35 <= float(args[args.index("--published-ago") + 1]) <= 60
    # The comment's screenshots land in the post's own folder, which the job panel shows.
    assert args[args.index("--evidence-dir") + 1].endswith("/automation_evidence/e1")
    assert execution(world)["first_comment_status"] == "submitted_verified"
    assert android_devices.job_on(SERIAL) is None


def test_comment_waits_while_the_phone_is_busy(world, monkeypatch):
    _published(world)
    runner(monkeypatch, world, [], {"status": "published", "comment": "posted"})
    android_devices.hold_for_job(SERIAL, "post:other")
    assert android_jobs.dispatch_comments(set()) == []


def test_interrupted_comment_is_never_sent_again(world):
    _published(world)
    execution(world)["first_comment_status"] = "phone_commenting"
    assert android_jobs.dispatch_comments(set()) == []
    assert execution(world)["first_comment_status"] == "submission_pending"


def test_runner_dying_after_the_send_tap_is_unverified(world, monkeypatch):
    _published(world)
    runner(monkeypatch, world, [{"event": "about_to_comment"}], {})

    async def go():
        android_jobs.dispatch_comments(set())
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert execution(world)["first_comment_status"] == "submitted_unverified"


def test_not_found_comment_retry_looks_for_a_post_since_the_publish_tap(world, monkeypatch):
    _published(world)
    execution(world)["first_comment_status"] = "failed_input_not_found"
    android_jobs.request_comment_retry("e1")
    assert execution(world)["first_comment_status"] == "phone_pending"
    runner(monkeypatch, world, [], {"status": "published", "comment": "posted"})

    async def go():
        android_jobs.dispatch_comments(set())
        await asyncio.sleep(0.05)
    asyncio.run(go())
    args = world["runs"][0]
    assert "--published-ago" not in args  # the Retry looks now, without the first comment's timing
    tapped = datetime.fromisoformat(execution(world)["publish_tapped_at"]).timestamp()
    assert abs(float(args[args.index("--posted-ago") + 1]) - (time.time() - tapped)) <= 5


def warming_claim(state, options=None):
    post = state["queue"]["daily_batches"][0]["posts"][0]
    post.update(type="warming", media_file="", base_caption="", first_comment=None, warming_options=options or {"max_seconds": 60})
    return claim(state)


def test_a_warming_visit_completes_without_publishing_or_a_post_cooldown(world, monkeypatch):
    seen = {}

    async def fake(args, record, on_event, hold=None):
        seen["args"] = args
        record["exit_code"] = 0
        return {"status": "completed", "warming_surface": "news_feed", "warming_surface_requested": "news_feed",
                "duration_seconds": 60, "scroll_actions": 9}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    android_jobs._last_post_at.pop("phone_1", None)
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world)))
    ex = execution(world)
    assert result == {"success": True, "status": "completed"}
    assert ex["status"] == "completed" and ex["warming_surface"] == "news_feed" and ex["warming_duration_seconds"] == 60
    assert not ex.get("published_at")
    assert "--task" in seen["args"] and seen["args"][seen["args"].index("--task") + 1] == "warming"
    assert seen["args"][seen["args"].index("--profile") + 1] == "phone_1"
    assert "--media" not in seen["args"]
    assert world["opened"] == [("phone_1", True)]
    assert "phone_1" not in android_jobs._last_post_at
    assert android_devices.job_on(RUNTIME["device_serial"]) is None


def test_a_warming_visit_saves_the_page_name_and_followers_it_read(world, monkeypatch):
    from backend.services import facebook_page
    saved = []
    monkeypatch.setattr(facebook_page, "record", lambda pid, snapshot, execution_id=None: saved.append((pid, snapshot)))

    async def fake(args, record, on_event, hold=None):
        record["exit_code"] = 0
        return {"status": "completed", "warming_surface": "profile", "warming_surface_requested": "profile",
                "duration_seconds": 60, "scroll_actions": 9,
                "account_snapshot": {"kind": "page", "name": "DailyScope USA", "followers": 1200}}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    asyncio.run(android_jobs.execute_queue_phone(warming_claim(world)))
    assert saved == [("phone_1", {"kind": "page", "name": "DailyScope USA", "followers": 1200})]


def test_page_info_retry_completes_without_opening_the_phone_when_all_fields_are_done(world, monkeypatch):
    from backend.services import page_info

    monkeypatch.setattr(android_jobs, "load_queue_for", lambda _: copy.deepcopy(world["queue"]))
    monkeypatch.setattr(page_info, "load_plan", lambda _: {
        "plan": {"bio": "Existing bio"}, "fields": {"bio": True},
        "last_run": {"fields": {"bio": "already_set"}},
    })
    monkeypatch.setattr(page_info, "load_kit", lambda: {"overwrite": False})
    saved = []
    monkeypatch.setattr(page_info, "_save_plan", lambda pid, plan: saved.append(plan))
    runner(monkeypatch, world, [], {"status": "completed"})

    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world, {"page_info": True})))

    assert result == {"success": True, "status": "completed"}
    ex = execution(world)
    assert ex["status"] == "completed" and ex["error"] is None
    assert ex["logs"] == ["This Page already has every chosen field."]
    assert world["opened"] == world["runs"] == []
    assert saved[0]["status"] == "done"
    assert saved[0]["last_run"]["fields"] == {"bio": "already_set"}
    assert android_devices.job_on(SERIAL) is None


def test_a_warming_visit_that_finds_the_account_stopped_holds_it(world, monkeypatch):
    held = []

    async def fake(args, record, on_event, hold=None):
        return {"status": "blocked", "reason": "logged out", "account_blocked": True}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    monkeypatch.setattr(android_jobs, "put_on_hold", lambda pid, note: held.append(pid))
    asyncio.run(android_jobs.execute_queue_phone(warming_claim(world)))
    assert execution(world)["status"] == "skipped_auth_required" and held == ["phone_1"]


def test_an_account_that_starts_travelling_waits_instead_of_failing(world, monkeypatch):
    monkeypatch.setattr(android_jobs.android_network, "open_account", lambda pid, job=False: {
        "ready": False, "travelling": True, "reason": "This proxy's exit moved: the account is travelling there"})
    result = asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert result["status"] == "deferred" and execution(world)["status"] == "pending"
    assert not execution(world).get("retry_count")
    assert android_devices.job_on(SERIAL) is None


def test_an_identity_check_after_the_publish_tap_is_a_clear_error_and_holds_the_account(world, monkeypatch):
    """Caroline Thompson, December 2026: "Confirm identity" came up while her reel uploaded."""
    held = []
    runner(monkeypatch, world, [{"event": "about_to_publish"}],
           {"status": "uncertain", "reason": "Facebook asks to confirm this account's identity: Confirm identity",
            "account_blocked": True, "account_block": "identity_verification_required"})
    monkeypatch.setattr(android_jobs, "put_on_hold", lambda pid, note: held.append((pid, note)))
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    # An error that says what Facebook wants, never uncertain; and never run again by the queue.
    assert ex["status"] == "skipped_auth_required" and ex["account_block"] == "identity_verification_required"
    assert ex["error"] == android_jobs.IDENTITY_AFTER_TAP_ERROR and "confirm its identity" in ex["error"]
    assert ex["publish_tapped_at"] and ex["status"] not in queue_scheduler.RUNNABLE_STATUSES
    assert held == [("phone_1", android_jobs.IDENTITY_HOLD_NOTE)]


def test_an_identity_check_before_the_tap_says_so(world, monkeypatch):
    held = []
    runner(monkeypatch, world, [], {"status": "blocked", "reason": "Facebook asks to confirm this account's identity",
                                    "account_blocked": True, "account_block": "identity_verification_required"})
    monkeypatch.setattr(android_jobs, "put_on_hold", lambda pid, note: held.append(note))
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert ex["status"] == "skipped_auth_required" and "identity verification" in ex["error"]
    assert held == [android_jobs.IDENTITY_HOLD_NOTE]


def test_a_logged_out_phone_shows_facebook_s_own_words_and_says_logged_out(world, monkeypatch):
    held = []
    reason = ("Facebook is logged out on this phone; it shows ['Join Facebook', 'Get started', "
              "'I already have a profile']. Log this account in again on the phone.")
    runner(monkeypatch, world, [], {"status": "blocked", "reason": reason, "account_blocked": True,
                                    "account_block": "logged_out"})
    monkeypatch.setattr(android_jobs, "put_on_hold", lambda pid, note: held.append(note))
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert ex["status"] == "skipped_auth_required" and ex["error"] == reason
    assert held == [android_jobs.LOGGED_OUT_HOLD_NOTE]


def test_a_logout_keeps_the_general_note(world, monkeypatch):
    held = []
    runner(monkeypatch, world, [], {"status": "blocked", "reason": "logged out", "account_blocked": True})
    monkeypatch.setattr(android_jobs, "put_on_hold", lambda pid, note: held.append(note))
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert held == [android_jobs.PHONE_BLOCKED_NOTE] and "account_block" not in execution(world)


def test_a_warming_visit_waits_for_a_busy_phone(world, monkeypatch):
    async def fake(args, record, on_event, hold=None):
        raise AssertionError("must not run")
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    android_devices.hold_for_job(RUNTIME["device_serial"], "post:other")
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world)))
    assert result["status"] == "deferred" and execution(world)["status"] == "pending"


def test_a_phone_that_could_not_open_fails_the_visit_without_running(world, monkeypatch):
    monkeypatch.setattr(android_jobs.android_network, "open_account", lambda pid, job=False: {"ready": False, "reason": "proxy down"})
    asyncio.run(android_jobs.execute_queue_phone(warming_claim(world)))
    assert execution(world)["status"] == "failed_before_publish" and "proxy down" in execution(world)["error"]
    assert android_devices.job_on(RUNTIME["device_serial"]) is None


# Taken at import, before the autouse fixture swaps in its stand-in.
REAL_PHONE_CONNECTED_NOW = android_devices.phone_connected_now


def test_auto_visits_only_use_a_set_up_idle_connected_primary_phone(monkeypatch):
    serial = RUNTIME["device_serial"]
    config = {"runtime": RUNTIME, "android_setup": {"state": "done"}}
    store = {"devices": {serial: {"role": "primary"}}}

    class Client:
        connected = [{"serial": serial, "state": "device"}]

        def devices(self):
            return self.connected
    monkeypatch.setattr(android_devices, "_client", Client)
    monkeypatch.setattr(android_devices, "phone_connected_now", REAL_PHONE_CONNECTED_NOW)
    monkeypatch.setattr(android_devices, "load_store", lambda: store)
    monkeypatch.setattr(android_jobs.android_live, "_sessions", {})
    assert android_jobs.can_take_auto_visit(config)
    assert not android_jobs.can_take_auto_visit({"runtime": RUNTIME, "android_setup": {"state": "waiting_login"}})
    android_jobs.android_live._sessions[serial] = object()
    assert not android_jobs.can_take_auto_visit(config)
    android_jobs.android_live._sessions.clear()
    android_devices.hold_for_job(serial, "post:x")
    assert not android_jobs.can_take_auto_visit(config)
    android_devices.release_job(serial)
    store["devices"][serial]["role"] = "secondary"
    assert not android_jobs.can_take_auto_visit(config)
    store["devices"][serial]["role"] = "primary"
    Client.connected = [{"serial": serial, "state": "offline"}]
    monkeypatch.setattr(android_devices, "_listing", None)  # the shared phone list is read again
    assert not android_jobs.can_take_auto_visit(config)


def test_a_reel_comment_is_timed_from_when_the_upload_was_confirmed(world, monkeypatch):
    _published(world, tapped_seconds_ago=120)
    execution(world)["published_at"] = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    runner(monkeypatch, world, [], {"status": "published", "comment": "posted"})

    async def go():
        assert android_jobs.dispatch_comments(set()) == ["e1"]
        await asyncio.sleep(0.05)
    asyncio.run(go())
    args = world["runs"][0]
    assert 25 <= float(args[args.index("--published-ago") + 1]) <= 40


def test_create_page_on_an_account_already_acting_as_a_page_is_skipped_not_failed(world, monkeypatch, tmp_path):
    from backend.services import page_create
    recorded = []
    plan = tmp_path / "plan.json"
    plan.write_text("{}")
    monkeypatch.setattr(page_create, "runner_file", lambda pid, eid: plan)
    monkeypatch.setattr(page_create, "record_result", lambda pid, eid, status, result, error, runner_started=False:
                        recorded.append((status, (result or {}).get("page"))))
    reason = "This account is using the Page 'Local Report' on the phone, so it already has a Page; no new Page was made."

    async def fake(args, record, on_event, hold=None):
        record["exit_code"] = 1
        return {"status": "skipped", "page": "already_page", "create_tapped": False, "reason": reason}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world, dict(page_create.RUN_OPTIONS))))
    ex = execution(world)
    assert result["status"] == "skipped_unsupported" and ex["status"] == "skipped_unsupported"
    assert ex["error"] == reason
    assert recorded == [("skipped_unsupported", "already_page")]


def test_switch_to_page_runs_its_own_task_and_keeps_the_page_it_ended_on(world, monkeypatch):
    from backend.services import page_switch
    seen = []

    async def fake(args, record, on_event, hold=None):
        seen.append(args)
        return {"status": "completed", "page": "already_page", "page_name": "Lens News",
                "account_snapshot": {"kind": "page", "name": "Lens News"}}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world, dict(page_switch.RUN_OPTIONS))))
    ex = execution(world)
    assert result["status"] == "completed" and ex["status"] == "completed"
    assert seen[0][seen[0].index("--task") + 1] == "switch_page" and "--plan" not in seen[0]
    assert ex["page_switch"] == "already_page" and ex["page_name"] == "Lens News"


def test_switch_to_page_without_a_page_is_skipped_not_failed(world, monkeypatch):
    from backend.services import page_switch

    async def fake(args, record, on_event, hold=None):
        return {"status": "skipped", "page": "no_page", "reason": "The profile switcher lists no Page for this account."}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world, dict(page_switch.RUN_OPTIONS))))
    assert result["status"] == "skipped_unsupported" and "no Page" in execution(world)["error"]


def test_switch_to_page_runs_are_queued_once_per_account():
    from backend.services import page_switch
    queue = {"daily_batches": []}
    now = datetime.now(timezone.utc)
    first = page_switch.add_run(queue, "acc1", now)
    page_switch.add_run(queue, "acc2", now)
    assert len(queue["daily_batches"]) == 1 and len(queue["daily_batches"][0]["posts"]) == 2
    assert page_switch.open_run(queue, "acc1") is first
    assert queue["daily_batches"][0]["posts"][0]["warming_options"]["switch_page"] is True


def test_check_followers_runs_its_own_task_and_records_the_reading(world, monkeypatch):
    from backend.services import facebook_page, followers_check
    seen, recorded = [], []
    monkeypatch.setattr(facebook_page, "record_from_result", lambda pid, result, eid=None: recorded.append(result))

    async def fake(args, record, on_event, hold=None):
        seen.append(args)
        return {"status": "completed", "followers": 1200, "page_name": "Lens News",
                "account_snapshot": {"kind": "page", "name": "Lens News", "followers": 1200}}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world, dict(followers_check.RUN_OPTIONS))))
    ex = execution(world)
    assert result["status"] == "completed" and ex["status"] == "completed"
    assert seen[0][seen[0].index("--task") + 1] == "check_followers" and "--warming-options" not in seen[0]
    assert ex["followers"] == 1200 and ex["page_name"] == "Lens News"
    assert recorded[0]["account_snapshot"]["followers"] == 1200


def test_check_followers_on_the_persons_profile_is_skipped_not_failed(world, monkeypatch):
    from backend.services import followers_check

    async def fake(args, record, on_event, hold=None):
        return {"status": "skipped", "reason": "The account acts as the person, not a Page: switch it to its Page first."}
    monkeypatch.setattr(android_jobs, "_run_runner", fake)
    result = asyncio.run(android_jobs.execute_queue_phone(warming_claim(world, dict(followers_check.RUN_OPTIONS))))
    assert result["status"] == "skipped_unsupported" and "acts as the person" in execution(world)["error"]


def test_check_followers_runs_are_queued_once_per_account():
    from backend.services import account_health, followers_check
    queue = {"daily_batches": []}
    now = datetime.now(timezone.utc)
    first = followers_check.add_run(queue, "acc1", now)
    followers_check.add_run(queue, "acc2", now)
    assert len(queue["daily_batches"]) == 1 and len(queue["daily_batches"][0]["posts"]) == 2
    assert followers_check.open_run(queue, "acc1") is first
    post = queue["daily_batches"][0]["posts"][0]
    assert post["warming_options"]["check_followers"] is True
    assert account_health.history_kind(post) == "followers_check"  # never counted as a warm-up visit


# --- upload rechecks -------------------------------------------------------------------------------

def _reel(world):
    post = world["queue"]["daily_batches"][0]["posts"][0]
    post.update(type="reel", media_file="clip.mp4")
    return post


def _unconfirmed(world, tapped_seconds_ago=900):
    _reel(world)
    ex = execution(world)
    tapped = datetime.now(timezone.utc) - timedelta(seconds=tapped_seconds_ago)
    ex.update(status="uncertain", stage="publish_clicked", scheduler_lease=None, publish_tapped_at=tapped.isoformat(),
              error="Facebook still showed its Posting bar 900 s after the publish tap; the upload may still finish",
              media_left_on_phone="content://media/external_primary/video/media/44",
              phone_recheck_status="pending", phone_recheck_due_at=tapped.isoformat())
    return ex


def _recheck(world):
    async def go():
        started = await android_jobs.dispatch_rechecks_off_loop(set())
        await asyncio.sleep(0.05)
        return started
    return asyncio.run(go())


def test_a_reel_left_uploading_gets_an_upload_recheck(world, monkeypatch):
    _reel(world)
    runner(monkeypatch, world, [{"event": "about_to_publish"}],
           {"status": "uncertain", "reason": "Facebook still showed its Posting bar 900 s after the publish tap",
            "upload_pending": True, "media_left": "content://media/1"})
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    ex = execution(world)
    assert (ex["status"], ex["phone_recheck_status"]) == ("uncertain", "pending")
    assert ex["publish_tapped_at"]
    assert [e["execution_id"] for e, _ in android_jobs.due_rechecks(world["queue"], time.time())] == ["e1"]


@pytest.mark.parametrize("kind, result", [
    ("reel", {"status": "uncertain", "reason": "the post did not show on the profile after 4 looks"}),
    ("photo", {"status": "uncertain", "reason": "Facebook still showed its Posting bar", "upload_pending": True}),
])
def test_other_unconfirmed_posts_get_no_recheck(world, monkeypatch, kind, result):
    if kind == "reel":
        _reel(world)
    runner(monkeypatch, world, [{"event": "about_to_publish"}], result)
    asyncio.run(android_jobs.execute_queue_phone(claim(world)))
    assert execution(world)["status"] == "uncertain"
    assert "phone_recheck_status" not in execution(world)


def test_a_reel_the_recheck_finds_becomes_published_and_its_comment_due(world, monkeypatch):
    _unconfirmed(world)
    runner(monkeypatch, world, [], {"status": "published", "recheck": "found"})
    assert _recheck(world) == ["e1"]
    args = world["runs"][0]
    assert args[args.index("--task") + 1] == "recheck"
    assert 880 <= float(args[args.index("--published-ago") + 1]) <= 960
    assert args[args.index("--media-uri") + 1] == "content://media/external_primary/video/media/44"
    assert world["holds"][0] == (SERIAL, "recheck:e1")
    ex = execution(world)
    assert (ex["status"], ex["stage"], ex["phone_recheck_status"]) == ("published", "published", "found")
    assert ex["error"] is None and ex["published_at"] and ex["review_status"] == "resolved_published"
    assert ex["media_left_on_phone"] is None
    # The first comment follows like any phone comment; the reel may carry its old publish time.
    assert (ex["first_comment_status"], ex["phone_comment_any_age"]) == ("phone_pending", True)
    assert ex["stage_history"][-1]["reason"] == "upload_recheck_found"
    assert android_devices.job_on(SERIAL) is None


@pytest.mark.parametrize("outcome", ["not_found", "still_uploading", "upload_error"])
def test_a_recheck_that_does_not_find_the_reel_leaves_it_unconfirmed(world, monkeypatch, outcome):
    _unconfirmed(world)
    runner(monkeypatch, world, [], {"status": "uncertain", "recheck": outcome})
    assert _recheck(world) == ["e1"]
    ex = execution(world)
    assert (ex["status"], ex["phone_recheck_status"]) == ("uncertain", outcome)
    assert ex["phone_recheck_note"] == android_jobs.RECHECK_NOTES[outcome]
    assert ex["error"].startswith("Facebook still showed")  # the original reason stays
    assert android_jobs.due_rechecks(world["queue"], time.time()) == []  # one look only


def test_a_recheck_whose_account_is_not_ready_tries_again_a_few_times(world, monkeypatch):
    _unconfirmed(world)
    monkeypatch.setattr(android_jobs.android_network, "open_account",
                        lambda pid, job=False: {"ready": False, "reason": "proxy check failed"})
    runner(monkeypatch, world, [], {"status": "published", "recheck": "found"})
    for start in range(1, android_jobs.MAX_RECHECK_STARTS + 1):
        execution(world)["phone_recheck_due_at"] = None
        assert _recheck(world) == ["e1"]
        assert execution(world)["phone_recheck_starts"] == start
    assert world["runs"] == []
    assert (execution(world)["status"], execution(world)["phone_recheck_status"]) == ("uncertain", "not_started")


def test_a_recheck_waits_for_a_busy_phone_and_a_paused_batch(world, monkeypatch):
    _unconfirmed(world)
    runner(monkeypatch, world, [], {"status": "published", "recheck": "found"})
    android_devices.hold_for_job(SERIAL, "post:other")
    assert _recheck(world) == []
    android_devices.release_job(SERIAL, "post:other")
    world["queue"]["daily_batches"][0]["paused"] = True
    assert _recheck(world) == []
    assert world["runs"] == [] and execution(world)["phone_recheck_status"] == "pending"


def test_no_recheck_once_the_account_has_posted_again(world, monkeypatch):
    ex = _unconfirmed(world)
    later = copy.deepcopy(ex)
    later.update(execution_id="e2", status="published", phone_recheck_status=None,
                 publish_tapped_at=datetime.now(timezone.utc).isoformat())
    world["queue"]["daily_batches"][0]["posts"][0]["executions"].append(later)
    runner(monkeypatch, world, [], {"status": "published", "recheck": "found"})
    assert _recheck(world) == []
    assert execution(world)["phone_recheck_status"] == "superseded"


def test_a_post_settled_by_the_person_is_not_rechecked(world, monkeypatch):
    _unconfirmed(world)
    execution(world)["status"] = "published"
    runner(monkeypatch, world, [], {"status": "published", "recheck": "found"})
    assert _recheck(world) == []
    assert execution(world)["phone_recheck_status"] is None


def test_an_interrupted_recheck_starts_again(world, monkeypatch):
    _unconfirmed(world)
    execution(world)["phone_recheck_status"] = "running"
    runner(monkeypatch, world, [], {"status": "published", "recheck": "found"})
    assert _recheck(world) == ["e1"]
    assert execution(world)["status"] == "published"


@pytest.mark.parametrize("companion", [
    {"updated": True, "from": "1.0", "to": "1.1"},
    {"error": "install refused", "to": "1.1"},
    {"waiting": "phone busy"},
])
def test_a_companion_app_update_is_noted_in_the_job_log(companion):
    # Opening the account may update the companion app; the note must not break the job.
    record = {"profile_id": "phone_1", "logs": []}
    android_jobs._note_companion(record, {"companion": companion})
    assert len(record["logs"]) == 1
    assert "event=companion_app" in record["logs"][0]["message"]
