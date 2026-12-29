"""Create Page on phone: who can run it, the queue item, and what each outcome leaves behind."""
import json
from datetime import datetime, timezone

import pytest

from automation.warming_options import normalize_warming_options
from backend.modules.page_manager import library
from backend.services import account_health, android_devices, page_create

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
PHONE = {"kind": "android_user", "device_serial": "S1", "android_user_id": 19}
UID = "61593245247095"


@pytest.fixture
def world(monkeypatch, tmp_path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(page_create, "PROFILES_DIR", profiles)
    monkeypatch.setattr(android_devices, "PROFILES_DIR", profiles)
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "page_manager")
    for profile_id, runtime, account in (("phone_1", PHONE, {"facebook_uid": UID}),
                                         ("phone_2", PHONE, {"facebook_uid": "61500000000002"}),
                                         ("on_page", PHONE, {"facebook_uid": "61500000000003", "page_id": "100000000000009"}),
                                         ("pc_1", {"kind": "docker"}, {"facebook_uid": "61500000000004"})):
        (profiles / profile_id).mkdir()
        (profiles / profile_id / "config.json").write_text(json.dumps(
            {"id": profile_id, "name": profile_id, "runtime": runtime, "account": account}))
    return profiles


def queued(profile_id="phone_1", name="Daily  Lens ", category="Digital creator"):
    queue: dict = {"daily_batches": []}
    clean = page_create.clean_values(name, category)
    execution = page_create.add_run(queue, profile_id, NOW)
    page_create.mark_queued(profile_id, execution["execution_id"], *clean)
    return queue, execution


def test_values_are_cleaned_and_checked():
    assert page_create.clean_values("  Daily   Lens ", " Digital  creator") == ("Daily Lens", "Digital creator")
    for name, category in (("", "Food"), ("Lens", ""), ("x" * 76, "Food"), ("!!!", "Food")):
        with pytest.raises(ValueError):
            page_create.clean_values(name, category)


def test_only_free_phone_accounts_can_create_a_page(world):
    queue = {"daily_batches": []}
    assert page_create.ready_reason("phone_1", queue) is None
    assert "phone accounts only" in page_create.ready_reason("pc_1", queue)
    assert "already works as a Page" in page_create.ready_reason("on_page", queue)
    assert page_create.ready_reason("missing", queue) == "Account not found"


def test_a_run_is_one_create_page_item_that_is_not_a_warm_up(world):
    queue, execution = queued()
    post = queue["daily_batches"][0]["posts"][0]
    assert post["type"] == "warming" and normalize_warming_options(post["warming_options"])["create_page"] is True
    assert execution["create_page"] is True and execution["status"] == "pending"
    assert account_health.history_kind(post) == "page_create"
    assert page_create.open_run(queue, "phone_1") is execution and page_create.open_run(queue, "phone_2") is None
    assert "already has a Create Page run" in page_create.ready_reason("phone_1", queue)


def test_the_runner_file_holds_the_plan_and_is_removed_when_the_run_ends(world):
    _, execution = queued()
    path = page_create.runner_file("phone_1", execution["execution_id"])
    assert json.loads(path.read_text()) == {"name": "Daily Lens", "category": "Digital creator", "dry_run": False}
    assert path.parent == world / "phone_1" and "automation_evidence" not in str(path)
    page_create.record_result("phone_1", execution["execution_id"], "failed_before_publish",
                              {"page": "failed", "create_tapped": False, "reason": "no Pages shortcut"})
    assert not path.exists()
    record = page_create.load_record("phone_1")
    assert record["status"] == "failed" and record["last_run"]["error"] == "no Pages shortcut"
    assert page_create.ready_reason("phone_1", {"daily_batches": []}) is None


def test_a_created_and_switched_page_joins_page_manager_with_the_account_working_as_it(world):
    _, execution = queued()
    page_create.record_result("phone_1", execution["execution_id"], "completed",
                              {"page": "created", "switched": True, "create_tapped": True})
    record = page_create.load_record("phone_1")
    assert record["status"] == "created" and record["switched"] is True
    page = library.get_page(record["page_id"])
    assert page["name"] == "Daily Lens" and page["category"] == "Digital creator" and library.is_local(page["page_id"])
    config = json.loads((world / "phone_1" / "config.json").read_text())
    assert config["account"]["page_id"] == page["page_id"]
    assert page["page_id"] in [entry["page_id"] for entry in library.pages_by_admin({UID}).get(UID, [])]
    # It now works as a Page: it cannot start another.
    assert "already works as a Page" in page_create.ready_reason("phone_1", {"daily_batches": []})


def test_a_page_made_without_switching_lists_the_admin_but_not_the_working_page(world):
    _, execution = queued()
    page_create.record_result("phone_1", execution["execution_id"], "completed",
                              {"page": "created", "switched": False, "create_tapped": True})
    record = page_create.load_record("phone_1")
    assert record["status"] == "created" and record["switched"] is False
    config = json.loads((world / "phone_1" / "config.json").read_text())
    assert "page_id" not in config["account"]
    assert record["page_id"] in [entry["page_id"] for entry in library.pages_by_admin({UID}).get(UID, [])]


@pytest.mark.parametrize("status,result,started", [
    ("uncertain", {"page": "uncertain", "create_tapped": True}, True),
    ("needs_review", {"page": "failed", "create_tapped": True}, True),   # logged out right after Create
    ("failed_before_publish", None, True),                               # the runner crashed
])
def test_a_run_that_may_have_created_the_page_needs_a_check_before_another(world, status, result, started):
    _, execution = queued()
    page_create.record_result("phone_1", execution["execution_id"], status, result, "boom", runner_started=started)
    assert page_create.load_record("phone_1")["status"] == "uncertain"
    empty = {"daily_batches": []}
    assert "may have created a Page" in page_create.ready_reason("phone_1", empty)
    assert page_create.ready_reason("phone_1", empty, confirm_retry=True) is None
    assert library.pages() == []


def test_a_queued_run_gone_from_the_queue_without_a_result_is_unknown(world):
    queue, _ = queued()
    assert page_create.view("phone_1", queue)["status"] == "queued"
    gone = {"daily_batches": []}
    assert page_create.view("phone_1", gone)["status"] == "unknown"
    assert "may have created a Page" in page_create.ready_reason("phone_1", gone)


def test_a_run_skipped_before_the_runner_is_simply_failed(world):
    _, execution = queued()
    page_create.record_result("phone_1", execution["execution_id"], "skipped_unsupported", None, "phone detached")
    assert page_create.load_record("phone_1")["status"] == "failed"


def test_a_rehearsal_tells_the_runner_to_stop_before_create(world):
    queue: dict = {"daily_batches": []}
    execution = page_create.add_run(queue, "phone_1", NOW)
    page_create.mark_queued("phone_1", execution["execution_id"], "Daily Lens", "Digital creator", rehearse=True)
    path = page_create.runner_file("phone_1", execution["execution_id"])
    assert json.loads(path.read_text())["dry_run"] is True
    page_create.record_result("phone_1", execution["execution_id"], "completed",
                              {"page": "would_create", "create_tapped": False})
    assert page_create.load_record("phone_1")["status"] == "rehearsed" and library.pages() == []
    assert page_create.ready_reason("phone_1", {"daily_batches": []}) is None


# --- Page names from Gemini ------------------------------------------------------------------------

@pytest.mark.parametrize("style,name,expected", [
    ("letters", "NTN", "NTN"),
    ("letters", "n.t.n", None),              # lower case is not an abbreviation
    ("letters", "NTN News", None),
    ("letters", "S.B.L.", "SBL"),
    ("letters_word", "ntn News", None),
    ("letters_word", "NTN News", "NTN News"),
    ("letters_word", "CNN Daily", None),     # a famous outlet's letters
    ("words", "Daily Lens News", "Daily Lens News"),
    ("words", "BBC Morning Report", None),
    ("words", "Lens", None),
    ("words", "#Daily Lens 🔥", "Daily Lens"),
])
def test_names_follow_their_style_and_never_borrow_famous_letters(style, name, expected):
    assert page_create.usable_name(name, style, set()) == expected


def test_suggested_names_skip_pages_already_known_and_repeats(world):
    library.create_page("", "NTN News")
    answers = iter([{"names": ["NTN News", "SBL Daily", "SBL Daily", "CNN Today", "KTR Report"]}, {"names": ["VRT Now"]}])
    calls = []

    def generate(config, **request):
        calls.append(request)
        return next(answers)

    names = page_create.suggest_names(None, 2, "letters_word", "local news", avoid=["KTR Report"], generate=generate)
    assert names == ["SBL Daily", "VRT Now"] and len(calls) == 2
    assert "NTN News" in calls[0]["context"]["avoid"] and calls[0]["context"]["topic"] == "local news"
    assert "SBL Daily" in calls[1]["context"]["avoid"]


def test_suggested_names_ask_again_until_there_are_enough(world):
    answers = iter([{"names": ["NTN News"]}, {"names": ["SBL Daily", "VRT Now"]}])
    names = page_create.suggest_names(None, 3, "letters_word", "news", generate=lambda config, **_: next(answers))
    assert names == ["NTN News", "SBL Daily", "VRT Now"]


def test_no_usable_name_is_an_error(world):
    with pytest.raises(ValueError):
        page_create.suggest_names(None, 1, "letters", "news", generate=lambda config, **_: {"names": ["CNN", "bbc"]})


def test_a_page_facebook_refused_after_create_is_failed_not_uncertain(world):
    _, execution = queued()
    reason = "Facebook won't let this account create a Page right now: 'Can't Create Page: ...'. No Page was made."
    page_create.record_result("phone_1", execution["execution_id"], "skipped_unsupported",
                              {"page": "denied", "create_tapped": True, "reason": reason}, None, runner_started=True)
    record = page_create.load_record("phone_1")
    assert record["status"] == "failed" and record["last_run"]["outcome"] == "denied"
    assert "may have created a Page" not in (page_create.ready_reason("phone_1", {"daily_batches": []}) or "")


def test_the_dialog_reads_every_account_with_one_queue_load(world, monkeypatch):
    from backend.modules.page_manager import router
    from backend.services import queue_service
    queue, _ = queued("phone_1")
    loads = []
    monkeypatch.setattr(queue_service, "load_recent_queue", lambda: loads.append(1) or queue)
    monkeypatch.setattr(queue_service, "load_posting_queue", lambda: pytest.fail("reads the whole history"))
    states = router.create_on_phone_states(router.CreateOnPhoneStates(profile_ids=["phone_1", "phone_2", "pc_1", "phone_1"]))["states"]
    assert loads == [1] and list(states) == ["phone_1", "phone_2", "pc_1"]
    assert states["phone_1"]["status"] == "queued" and "already has a Create Page run" in states["phone_1"]["blocked_reason"]
    assert states["phone_2"]["blocked_reason"] is None
    assert "phone accounts only" in states["pc_1"]["blocked_reason"]


def test_a_retry_that_finds_the_account_on_the_page_it_asked_for_records_it_created(world):
    _, execution = queued(name="Canyon Edge Dispatch", category="News & media website")
    reason = "This account is using the Page 'Dispatch' on the phone, so it already has a Page; no new Page was made."
    page_create.record_result("phone_1", execution["execution_id"], "skipped_unsupported",
                              {"page": "already_page", "using_page": "Dispatch", "create_tapped": False,
                               "reason": reason}, None, runner_started=True)
    record = page_create.load_record("phone_1")
    assert record["status"] == "created" and record["switched"] is True
    page = library.get_page(record["page_id"])
    assert page["name"] == "Canyon Edge Dispatch"


def test_an_account_found_on_another_page_is_not_recorded_created(world):
    for using in ("Metro News", "Edge"):
        _, execution = queued(name="Canyon Edge Dispatch", category="News & media website")
        page_create.record_result("phone_1", execution["execution_id"], "skipped_unsupported",
                                  {"page": "already_page", "using_page": using, "create_tapped": False}, None,
                                  runner_started=True)
        assert page_create.load_record("phone_1")["status"] == "failed"
    assert library.pages() == []
