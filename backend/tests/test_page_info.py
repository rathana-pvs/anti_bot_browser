"""Fill Page info: the saved kit, plans made from it, and the queue items that fill a Page."""
import json
import re
import random
from datetime import datetime, timezone

import pytest

from automation.warming_options import normalize_warming_options
from backend.services import android_jobs, page_info

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
PHONE = {"kind": "android_user", "device_serial": "S1", "android_user_id": 19}


def fake_gemini(**overrides):
    answer = {"bio": "Daily headlines from across America and the world, explained in plain words. #news",
              "email_name": "Rathana", "city": "Evansville", "region": "Indiana", "zip": "47708 ", "area_code": "812"}
    answer.update(overrides)
    calls = []

    def generate(config, **kwargs):
        calls.append(kwargs)
        return answer
    generate.calls = calls
    return generate


@pytest.fixture
def world(monkeypatch, tmp_path):
    profiles, data = tmp_path / "profiles", tmp_path / "data"
    profiles.mkdir()
    data.mkdir()
    monkeypatch.setattr(page_info, "PROFILES_DIR", profiles)
    monkeypatch.setattr(page_info, "KIT_FILE", data / "page_info_kit.json")
    monkeypatch.setattr(page_info, "PHOTOS_FILE", data / "page_info_photos.json")
    pool = [{"id": "px1", "city": "Francisco", "region": "Indiana", "country": "United States", "country_code": "US",
             "timezone": "America/Chicago"}]
    import backend.services.proxy_service as proxy_service
    monkeypatch.setattr(proxy_service, "load_proxy_pool", lambda: pool)
    photos = {}
    for kind in ("profile", "cover"):
        folder = tmp_path / kind
        folder.mkdir()
        for index in range(2):
            (folder / f"{kind}{index}.jpg").write_bytes(b"\xff\xd8\xff")
        (folder / "notes.txt").write_text("not a photo")
        photos[kind] = folder
    for index in (1, 2, 3):
        account = profiles / f"profile_00{index}"
        account.mkdir()
        (account / "config.json").write_text(json.dumps({
            "name": f"Heritage Daily {index}", "runtime": PHONE, "network": {"proxy_id": "px1"}}))
    page_info.save_kit({"websites": ["https://www.AsianDot.com/news", "globdot.com", "globdot.com"],
                        "profile_folder": str(photos["profile"]), "cover_folder": str(photos["cover"]),
                        "topic": "usa_world", "fields": {}})
    return {"profiles": profiles, "photos": photos}


def test_the_kit_is_remembered_with_plain_domains(world):
    kit = page_info.load_kit()
    assert kit["websites"] == ["asiandot.com", "globdot.com"]
    assert kit["fields"] == {field: True for field in page_info.FIELDS}
    view = page_info.kit_view()
    assert view["profile_photos"] == {"total": 2, "unused": 2}


@pytest.mark.parametrize("value, message", [
    ({"websites": ["not a site"]}, "Not a website"),
    ({"topic": "sports"}, "Choose USA news"),
    ({"profile_folder": "/no/such/folder"}, "Folder not found"),
])
def test_a_bad_kit_is_refused(world, value, message):
    with pytest.raises(ValueError, match=message):
        page_info.save_kit(value)


def test_a_plan_uses_the_kit_the_exit_location_and_gemini(world):
    generate = fake_gemini()
    record = page_info.make_plan("profile_001", object(), generate=generate, rng=random.Random(1))
    plan = record["plan"]
    assert plan["website"] in ("asiandot.com", "globdot.com")
    assert plan["email"] == f"rathana@{plan['website']}"
    assert "#" not in plan["bio"] and plan["bio"].startswith("Daily headlines")
    assert plan["address"] == {"street": "Evansville", "city": "Evansville", "region": "Indiana",
                               "country": "United States", "zip": "47708"}
    assert plan["profile_photo"].endswith(".jpg") and plan["cover_photo"].endswith(".jpg")
    assert re.fullmatch(r"\+1 812-555-01\d\d", plan["phone"])
    assert record["status"] == "planned" and record["location"]["city"] == "Francisco"
    context = generate.calls[0]["context"]
    assert context["location"]["region"] == "Indiana" and "United States" in context["topic"]
    assert json.loads((world["profiles"] / "profile_001" / "page_info.json").read_text())["plan"] == plan


def test_photos_go_to_different_accounts_until_every_one_is_used(world):
    first = page_info.make_plan("profile_001", object(), generate=fake_gemini())["plan"]
    second = page_info.make_plan("profile_002", object(), generate=fake_gemini())["plan"]
    assert first["profile_photo"] != second["profile_photo"]
    assert first["cover_photo"] != second["cover_photo"]
    # A new plan for the same account keeps its own photo and website.
    again = page_info.make_plan("profile_001", object(), generate=fake_gemini())["plan"]
    assert again["profile_photo"] == first["profile_photo"] and again["website"] == first["website"]
    # With every photo taken, a third account still gets one.
    assert page_info.make_plan("profile_003", object(), generate=fake_gemini())["plan"]["profile_photo"]


def test_pc_accounts_get_plans_and_unknown_exits_are_refused(world):
    config = world["profiles"] / "profile_002" / "config.json"
    config.write_text(json.dumps({"name": "PC", "network": {"proxy_id": "px1"}}))
    assert page_info.make_plan("profile_002", object(), generate=fake_gemini())["plan"]["email"]
    config.write_text(json.dumps({"name": "P", "runtime": PHONE, "network": {"proxy_id": "missing"}}))
    with pytest.raises(ValueError, match="exit location"):
        page_info.make_plan("profile_002", object(), generate=fake_gemini())


def test_an_unusable_answer_saves_no_plan(world):
    with pytest.raises(ValueError, match="not usable"):
        page_info.make_plan("profile_001", object(), generate=fake_gemini(bio="Hi"))
    assert page_info.load_plan("profile_001") is None


def test_edits_and_the_runner_values(world):
    page_info.make_plan("profile_001", object(), generate=fake_gemini())
    record = page_info.edit_plan("profile_001", {"bio": "  Our  own words  ", "email": "News@AsianDot.com",
                                                 "fields": {"cover_photo": False}})
    assert record["plan"]["bio"] == "Our own words" and record["plan"]["email"] == "news@asiandot.com"
    values = page_info.runnable(record)
    assert set(values) == {"bio", "website", "email", "phone", "address", "profile_photo"}
    with pytest.raises(ValueError, match="Not an email"):
        page_info.edit_plan("profile_001", {"email": "nobody"})
    with pytest.raises(ValueError, match="255"):
        page_info.edit_plan("profile_001", {"bio": "x" * 256})


def test_a_run_is_one_page_info_item_that_starts_now(world):
    queue = {"daily_batches": []}
    execution = page_info.add_run(queue, "profile_001", NOW)
    batch = queue["daily_batches"][0]
    post = batch["posts"][0]
    assert page_info.is_page_info_batch(batch) and batch["schedule_window"]["start_now"] is True
    assert post["type"] == "warming" and normalize_warming_options(post["warming_options"])["page_info"] is True
    assert android_jobs.unsupported_reason(post) is None
    assert page_info.open_run(queue, "profile_001") is execution and page_info.open_run(queue, "profile_002") is None
    page_info.add_run(queue, "profile_002", NOW)
    assert len(queue["daily_batches"]) == 1 and len(batch["posts"]) == 2


def test_the_result_is_kept_with_the_plan(world):
    page_info.make_plan("profile_001", object(), generate=fake_gemini())
    path = page_info.runner_plan_file("profile_001", "exec_pageinfo_1")
    assert json.loads(path.read_text())["email"].startswith("rathana@")
    page_info.record_result("profile_001", "exec_pageinfo_1", "completed",
                            {"status": "completed", "fields": {"bio": "filled", "email": "already_set"}})
    record = page_info.load_plan("profile_001")
    assert record["status"] == "done" and record["last_run"]["fields"]["bio"] == "filled"
    page_info.record_result("profile_001", "exec_pageinfo_2", "completed",
                            {"status": "completed", "fields": {"bio": "failed: no Save"}})
    assert page_info.load_plan("profile_001")["status"] == "partial"
    page_info.record_result("profile_001", "exec_pageinfo_3", "failed_before_publish", None, "phone not ready")
    record = page_info.load_plan("profile_001")
    assert record["status"] == "failed" and record["last_run"]["error"] == "phone not ready"


def test_the_phone_is_a_fiction_range_number_kept_across_plans(world):
    first = page_info.make_plan("profile_001", object(), generate=fake_gemini())["plan"]["phone"]
    assert page_info.make_plan("profile_001", object(), generate=fake_gemini())["plan"]["phone"] == first
    # Another city's area code gives a new number in that code.
    moved = page_info.make_plan("profile_001", object(), generate=fake_gemini(city="Indianapolis", area_code="317"))
    assert moved["plan"]["phone"].startswith("+1 317-555-01")
    # No phone without a usable US area code.
    for code in ("", "123", "999", "81"):
        assert page_info.make_plan("profile_002", object(), generate=fake_gemini(area_code=code))["plan"]["phone"] == ""
    record = page_info.edit_plan("profile_002", {"phone": " +1 (812) 555-0100 "})
    assert record["plan"]["phone"] == "+1 (812) 555-0100"
    with pytest.raises(ValueError, match="Not a phone"):
        page_info.edit_plan("profile_002", {"phone": "call me"})


def test_a_phone_outside_the_us_is_not_planned(world, monkeypatch):
    import backend.services.proxy_service as proxy_service
    monkeypatch.setattr(proxy_service, "load_proxy_pool", lambda: [
        {"id": "px1", "city": "London", "region": "England", "country": "United Kingdom", "country_code": "GB"}])
    plan = page_info.make_plan("profile_001", object(), generate=fake_gemini(city="London", region="England"))["plan"]
    assert plan["phone"] == "" and "phone" not in page_info.runnable(page_info.load_plan("profile_001"))


def test_a_pc_run_shares_its_photos_with_the_container_and_removes_them(world, monkeypatch, tmp_path):
    import backend.config
    shared = tmp_path / "shared_media"
    monkeypatch.setattr(backend.config, "SHARED_MEDIA_DIR", shared)
    config = world["profiles"] / "profile_002" / "config.json"
    config.write_text(json.dumps({"name": "PC", "network": {"proxy_id": "px1"}}))
    page_info.make_plan("profile_002", object(), generate=fake_gemini())
    values = json.loads(page_info.runner_plan_file("profile_002", "exec_pageinfo_9").read_text())
    assert values["profile_photo"] == "/data/shared_media/page_info/exec_pageinfo_9_profile_photo.jpg"
    assert (shared / "page_info" / "exec_pageinfo_9_cover_photo.jpg").is_file()
    page_info.record_result("profile_002", "exec_pageinfo_9", "completed", {"fields": {"bio": "filled"}})
    assert not list((shared / "page_info").iterdir())
    # A phone run keeps the photos where they are: the phone gets them through its gallery.
    page_info.make_plan("profile_001", object(), generate=fake_gemini())
    values = json.loads(page_info.runner_plan_file("profile_001", "exec_pageinfo_10").read_text())
    assert values["profile_photo"].startswith(str(world["photos"]["profile"]))


def test_fields_already_done_are_skipped_and_kept_across_runs(world):
    page_info.make_plan("profile_001", object(), generate=fake_gemini())
    page_info.record_result("profile_001", "exec_pageinfo_1", "completed", {"fields": {
        "bio": "filled", "website": "already_set", "email": "failed: still empty after saving",
        "phone": "filled", "address": "already_set", "profile_photo": "filled", "cover_photo": "failed: no Save"}})
    record = page_info.load_plan("profile_001")
    assert set(page_info.runnable(record)) == {"email", "cover_photo"}
    # The next run only reports what it touched; the earlier done fields stay in the result.
    page_info.record_result("profile_001", "exec_pageinfo_2", "completed",
                            {"fields": {"email": "filled", "cover_photo": "filled"}})
    record = page_info.load_plan("profile_001")
    assert record["status"] == "done" and record["last_run"]["fields"]["bio"] == "filled"
    with pytest.raises(ValueError, match="already has every chosen field"):
        page_info.runnable(record)
    # A new plan keeps what the Page already has.
    record = page_info.make_plan("profile_001", object(), generate=fake_gemini())
    with pytest.raises(ValueError, match="already has every chosen field"):
        page_info.runnable(record)


def test_overwrite_is_off_by_default_and_sends_every_chosen_field(world):
    assert page_info.load_kit()["overwrite"] is False
    page_info.make_plan("profile_001", object(), generate=fake_gemini())
    page_info.record_result("profile_001", "exec_pageinfo_1", "completed", {"fields": {
        field: "already_set" for field in page_info.FIELDS}})
    record = page_info.load_plan("profile_001")
    assert record["status"] == "done"
    with pytest.raises(ValueError, match="already has every chosen field"):
        page_info.runner_plan_file("profile_001", "exec_pageinfo_2")
    page_info.save_kit({**page_info.load_kit(), "overwrite": True})
    assert page_info.load_kit()["overwrite"] is True
    values = json.loads(page_info.runner_plan_file("profile_001", "exec_pageinfo_3").read_text())
    assert values["overwrite"] is True and {"bio", "email", "phone", "profile_photo"} <= set(values)
    page_info.record_result("profile_001", "exec_pageinfo_3", "completed", {"fields": {"bio": "replaced"}})
    assert page_info.load_plan("profile_001")["status"] == "done"
