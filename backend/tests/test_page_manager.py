"""Page Manager: Pages, their admins by UID, where each admin is, and accounts' working Pages."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.modules.page_manager import library, pages
from backend.modules.page_manager.library import PageError
from backend.modules.page_manager.router import router
from backend.services import android_devices, facebook_page

PAGE, OTHER = "100000000000001", "100000000000002"
ANN, BOB, CARA, DAN = "61500000001", "61500000002", "61500000003", "61500000004"


@pytest.fixture
def env(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "page_manager")
    monkeypatch.setattr(android_devices, "PROFILES_DIR", profiles)
    monkeypatch.setattr(facebook_page, "PROFILES_DIR", profiles)
    monkeypatch.setattr(android_devices, "load_store", lambda: {"devices": {"PHONE1": {"label": "Pixel 7"}}})
    state = {"health": {}, "backups": {}, "names": {}, "holders": []}
    from backend.modules.phone_manager import library as phone_library
    monkeypatch.setattr(phone_library, "current_holders", lambda phone=None: state["holders"])
    state["history"], state["connected"] = {}, set()
    monkeypatch.setattr(pages, "_phone_history", lambda: state["history"])
    monkeypatch.setattr(pages, "_connected_phones", lambda: state["connected"])
    monkeypatch.setattr(pages, "_health", lambda: state["health"])
    monkeypatch.setattr(pages, "_backups", lambda: state["backups"])
    monkeypatch.setattr(pages, "_identity_names", lambda: state["names"])
    state["logins"] = {}
    monkeypatch.setattr(pages, "_saved_logins", lambda: state["logins"])

    monkeypatch.setattr(pages, "_proxies", lambda: {"px1": {"host": "1.2.3.4"}})

    def account(profile_id, name, uid=None, *, page_id=None, phone=False, hold=False, detached=False, reading=None,
                proxy=None):
        runtime = {"kind": "android_user", "device_serial": "PHONE1", "android_user_id": 3,
                   "android_user_name": "Work", "detached": detached} if phone else {"kind": "docker"}
        acct = {}
        if uid:
            acct["facebook_uid"] = uid
        if page_id:
            acct["page_id"] = page_id
        if hold:
            acct["on_hold"] = {"since": "2026-12-01T00:00:00+00:00", "note": "proxy change"}
        folder = profiles / profile_id
        folder.mkdir()
        (folder / "config.json").write_text(json.dumps({"id": profile_id, "name": name, "runtime": runtime,
                                                        "account": acct, "network": {"proxy_id": proxy}}))
        if reading:
            (folder / "facebook_page.json").write_text(json.dumps(reading))
    state["account"] = account
    state["profiles"] = profiles
    return state


def config(env, profile_id):
    return json.loads((env["profiles"] / profile_id / "config.json").read_text())


def page_of(page_id=PAGE):
    return next(page for page in pages.overview()["pages"] if page["page_id"] == page_id)


# --- library ---------------------------------------------------------------------------------------

def test_page_ids_come_from_the_number_or_a_link_that_carries_it():
    assert library.parse_page_id(f" {PAGE} ") == PAGE
    assert library.parse_page_id(f"https://www.facebook.com/profile.php?id={PAGE}") == PAGE
    assert library.parse_page_id(f"facebook.com/people/Some-Page/{PAGE}/") == PAGE
    with pytest.raises(PageError, match="username"):
        library.parse_page_id("https://www.facebook.com/somepage")
    with pytest.raises(PageError):
        library.parse_page_id("12")


def test_a_page_is_created_once_and_edited(env):
    library.create_page(PAGE, "  Daily   News ", tags=["news", "News", " km "])
    with pytest.raises(PageError, match="already"):
        library.create_page(PAGE, "Again")
    page = library.update_page(PAGE, {"group_name": "Clients", "status": "archived"})
    assert (page["name"], page["tags"], page["group_name"], page["status"]) == ("Daily News", ["news", "km"], "Clients", "archived")
    with pytest.raises(PageError):
        library.update_page(PAGE, {"name": " "})
    with pytest.raises(PageError):
        library.update_page(PAGE, {"status": "gone"})


def test_an_identity_is_an_admin_of_a_page_once(env):
    library.create_page(PAGE, "Daily News")
    library.add_admin(PAGE, ANN)
    library.add_admin(PAGE, ANN)  # again: still one admin
    assert [row["uid"] for row in library.pages()[0]["admin_rows"]] == [ANN]
    with pytest.raises(PageError):
        library.add_admin(PAGE, "not-a-uid")
    with pytest.raises(PageError):
        library.add_admin(OTHER, ANN)


# --- where each admin is ---------------------------------------------------------------------------

def test_each_admin_shows_where_it_is_and_the_page_is_at_risk_below_two_live(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("pc1", "Ann PC", ANN)
    env["account"]("ph1", "Bob phone", BOB, phone=True, hold=True)
    env["backups"] = {CARA: {"count": 2, "latest": 1.0, "sources": ["hybrid"]}}
    env["names"] = {CARA: "Cara"}
    for uid in (ANN, BOB, CARA, DAN):
        library.add_admin(PAGE, uid)
    page = page_of()
    states = {admin["uid"]: admin["state"] for admin in page["admins"]}
    assert states == {ANN: "live", BOB: "held", CARA: "backup_only", DAN: "missing"}
    bob = next(admin for admin in page["admins"] if admin["uid"] == BOB)
    assert bob["account"]["where"]["label"] == "Pixel 7 · Work"
    assert next(a for a in page["admins"] if a["uid"] == CARA)["name"] == "Cara"
    assert (page["admin_count"], page["live_admins"], page["at_risk"]) == (4, 1, True)
    assert pages.admin_counts() == {PAGE: {"live": 1, "total": 4}}  # what Devices shows next to the Page
    assert all(admin["saved_login"] is None for admin in page["admins"])
    env["logins"] = {CARA: {"password": True, "two_factor": False}}
    logins = {admin["uid"]: admin["saved_login"] for admin in page_of()["admins"]}
    assert logins[CARA] == {"password": True, "two_factor": False} and logins[ANN] is None

    env["health"] = {"pc1": {"stage": "attention"}}
    assert page_of()["admins"][0]["state"] == "attention"


def test_a_detached_account_does_not_count_as_live(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("ph1", "Ann phone", ANN, phone=True, detached=True)
    env["backups"] = {ANN: {"count": 1, "latest": 1.0, "sources": ["phone_manager"]}}
    library.add_admin(PAGE, ANN)
    assert page_of()["admins"][0]["state"] == "backup_only"


def test_an_account_working_as_a_page_is_listed_under_it_even_without_a_uid(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("pc1", "No UID yet", page_id=PAGE)
    admins = page_of()["admins"]
    assert len(admins) == 1 and admins[0]["uid"] is None and admins[0]["account"]["profile_id"] == "pc1"
    assert admins[0]["listed"] is False


# --- working Page ----------------------------------------------------------------------------------

def test_setting_a_working_page_adds_the_accounts_uid_as_admin_and_can_be_cleared(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("pc1", "Ann", ANN)
    pages.set_working_page("pc1", PAGE)
    assert config(env, "pc1")["account"]["page_id"] == PAGE
    rows = library.pages()[0]["admin_rows"]
    assert [(row["uid"], row["source"]) for row in rows] == [(ANN, library.ACCOUNT)]
    assert len(page_of()["admins"]) == 1  # the account and its admin row are one entry

    with pytest.raises(PageError, match="works as this Page"):
        pages.remove_admin(PAGE, ANN)
    with pytest.raises(PageError, match="still work as this Page"):
        pages.delete_page(PAGE)

    pages.set_working_page("pc1", None)
    assert "page_id" not in config(env, "pc1")["account"]
    pages.remove_admin(PAGE, ANN)
    pages.delete_page(PAGE)
    assert library.pages() == []


def test_a_working_page_must_exist_and_the_account_must_be_usable(env):
    env["account"]("ph1", "Gone", ANN, phone=True, detached=True)
    with pytest.raises(PageError, match="not in Page Manager"):
        pages.set_working_page("ph1", PAGE)
    library.create_page(PAGE, "Daily News")
    with pytest.raises(PageError, match="lost its phone user"):
        pages.set_working_page("ph1", PAGE)
    with pytest.raises(PageError, match="does not exist"):
        pages.set_working_page("../etc", PAGE)


def test_the_settings_form_cannot_change_the_working_page():
    from backend.services import account_hold
    assert "page_id" in account_hold.SERVER_KEYS


# --- suggestions -----------------------------------------------------------------------------------

def test_accounts_reading_the_same_page_name_are_suggested_together_never_merged(env):
    reading = {"kind": "page", "name": "Daily News", "followers": 1200, "seen_at": "2026-12-01T00:00:00+00:00"}
    env["account"]("a", "Daily News", ANN, reading=reading)
    env["account"]("b", "Daily News 2", BOB, reading={**reading, "name": "daily news", "followers": 1500})
    env["account"]("c", "Other", CARA, reading={**reading, "name": "Other"})
    suggestions = pages.overview()["suggestions"]
    assert [(s["name"], len(s["accounts"]), s["followers"]) for s in suggestions] == [("Daily News", 2, 1500), ("Other", 1, 1200)]
    assert library.pages() == []

    library.create_page(PAGE, "Daily News")
    pages.set_working_page("a", PAGE)
    # b has no working Page yet: still suggested, pointing to the Page with the same name.
    assert [(s["name"], s["matching_pages"]) for s in pages.overview()["suggestions"]] == [("daily news", [PAGE]), ("Other", [])]
    assert page_of()["followers"] == 1200


def test_a_listed_admin_whose_working_page_is_cleared_is_not_also_suggested(env):
    # An account that works as a Page is added as its admin by UID. Clearing the working Page keeps
    # the admin row, so the account is still listed under the Page: it must not reappear as a
    # suggestion for that same name, which would look like a duplicate Page.
    library.create_page(PAGE, "Daily News")
    env["account"]("a", "Daily News", ANN,
                   reading={"kind": "page", "name": "Daily News", "followers": 221,
                            "seen_at": "2026-12-01T00:00:00+00:00"})
    pages.set_working_page("a", PAGE)
    pages.set_working_page("a", None)  # working Page gone, admin row by UID stays
    assert "page_id" not in config(env, "a")["account"]
    assert [admin["uid"] for admin in page_of()["admins"]] == [ANN]
    assert pages.overview()["suggestions"] == []


def test_a_persons_own_facebook_name_is_never_suggested_as_a_page(env):
    # A phone account still on its personal profile (which shows followers) reads its own name.
    env["names"] = {ANN: "Williams Stephen", BOB: "Wm Sean"}
    reading = {"kind": "page", "seen_at": "2026-12-01T00:00:00+00:00"}
    env["account"]("a", "Log 038", ANN, phone=True, reading={**reading, "name": "Williams Stephen"})
    env["account"]("b", "No. 55", BOB, phone=True, reading={**reading, "name": "williams stephen"})
    env["account"]("c", "Daily News", CARA, phone=True, reading={**reading, "name": "Daily News", "followers": 900})
    assert [s["name"] for s in pages.overview()["suggestions"]] == ["Daily News"]


def test_a_phone_user_logged_in_as_its_page_is_suggested_and_flagged(env):
    # Facebook on the phone works as the Page: Phone Manager reads the Page's name as the login.
    env["names"] = {ANN: "Metro News", BOB: "Capitol Daily", CARA: "Capitol Daily"}
    reading = {"kind": "page", "seen_at": "2026-12-01T00:00:00+00:00"}
    env["account"]("a", "Metro News", ANN, phone=True, reading={**reading, "name": "Metro News", "followers": 11})
    # Another identity has that login name too: it may be a person, so it stays out.
    env["account"]("b", "Capitol Daily", BOB, phone=True, reading={**reading, "name": "Capitol Daily"})
    [suggestion] = pages.overview()["suggestions"]
    assert (suggestion["name"], suggestion["own_login_name"], suggestion["followers"]) == ("Metro News", True, 11)
    env["account"]("c", "Daily News", "61500000044", phone=True, reading={**reading, "name": "Daily News"})
    flags = {s["name"]: s["own_login_name"] for s in pages.overview()["suggestions"]}
    assert flags == {"Metro News": True, "Daily News": False}


def test_only_a_name_matching_the_account_or_a_known_page_is_suggested(env):
    reading = {"kind": "page", "seen_at": "2026-12-01T00:00:00+00:00"}
    env["account"]("a", "Village Stories", ANN, phone=True, reading={**reading, "name": "News & media website"})
    env["account"]("b", "Insight Lense", BOB, reading={**reading, "name": "Insight Lens"})  # an OCR slip
    env["account"]("c", "Log 019", CARA, reading={**reading, "name": "Zonia Pamela"})
    assert [s["name"] for s in pages.overview()["suggestions"]] == ["Insight Lens"]
    # Shown as a Page with its admins: each account says where it is and its state.
    [admin] = pages.overview()["suggestions"][0]["accounts"]
    assert (admin["name"], admin["uid"], admin["state"], admin["where"]["surface"]) == ("Insight Lense", BOB, "live", "pc")
    library.create_page(PAGE, "Zonia Pamela")  # a known Page's name is a match too
    assert [s["name"] for s in pages.overview()["suggestions"]] == ["Insight Lens", "Zonia Pamela"]


def test_same_name_allows_slips_but_not_other_names():
    assert pages.same_name("Insight Lens", "Insight Lense")
    assert pages.same_name("Metro News", "metro news")
    assert not pages.same_name("News & media website", "Village Stories")
    assert not pages.same_name("Zonia Pamela", "Log 019")

def test_a_pc_account_whose_browser_shows_the_personal_profile_is_not_suggested(env, monkeypatch):
    from backend.services import browser_identity
    cookies = {"a": {"uid": ANN, "page_id": None}, "b": None}
    monkeypatch.setattr(browser_identity, "read", lambda profile_id: cookies.get(profile_id))
    reading = {"kind": "page", "seen_at": "2026-12-01T00:00:00+00:00"}
    env["account"]("a", "Zonia Pamela", ANN, reading={**reading, "name": "Zonia Pamela"})
    env["account"]("b", "Daily News", BOB, reading={**reading, "name": "Daily News"})  # cookie unreadable: kept
    assert [s["name"] for s in pages.overview()["suggestions"]] == ["Daily News"]


def test_a_page_added_from_the_cookie_takes_its_name_from_its_accounts_readings(env):
    library.create_page(PAGE, library.PLACEHOLDER_NAME.format(PAGE), source=library.SEEN)
    env["account"]("a", "Ann", ANN, page_id=PAGE, reading={"kind": "page", "name": "Old Name", "seen_at": "2026-12-01T00:00:00+00:00"})
    env["account"]("b", "Bob", BOB, page_id=PAGE, reading={"kind": "page", "name": "World Report", "seen_at": "2026-12-05T00:00:00+00:00"})
    assert page_of()["name"] == "World Report"
    assert library.get_page(PAGE)["name"] == "World Report"  # saved, not only shown
    library.update_page(PAGE, {"name": "My Name"})
    assert page_of()["name"] == "My Name"  # a name the person gave stays


# --- API -------------------------------------------------------------------------------------------

def test_the_api_creates_a_page_from_a_suggestion_and_refuses_bad_input(env):
    env["account"]("a", "Ann", ANN)
    env["account"]("b", "Bob", BOB)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    created = client.post("/api/page-manager/pages", json={
        "page_id": f"https://facebook.com/profile.php?id={PAGE}", "name": "Daily News", "profile_ids": ["a", "b"]})
    assert created.status_code == 200 and created.json()["page_id"] == PAGE
    listing = client.get("/api/page-manager/pages").json()
    assert {admin["uid"] for admin in listing["pages"][0]["admins"]} == {ANN, BOB}
    assert client.post("/api/page-manager/pages", json={"page_id": "somepage", "name": "X"}).status_code == 400
    assert client.post(f"/api/page-manager/pages/{PAGE}/admins", json={"uid": CARA}).status_code == 200
    assert client.delete(f"/api/page-manager/pages/{PAGE}/admins/{CARA}").status_code == 200
    assert client.put("/api/page-manager/accounts/a/page", json={"page_id": None}).json() == {"profile_id": "a", "page_id": None}
    accounts = {row["profile_id"]: row for row in client.get("/api/page-manager/accounts").json()}
    assert accounts["a"]["page_id"] is None and accounts["b"]["page_id"] == PAGE
    assert {row["uid"] for row in client.get("/api/page-manager/candidates").json()} == {ANN, BOB}
    moved = client.patch(f"/api/page-manager/pages/{PAGE}", json={"link": "https://facebook.com/profile.php?id=100000000000555", "name": "Daily"})
    assert moved.status_code == 200 and (moved.json()["page_id"], moved.json()["name"]) == ("100000000000555", "Daily")
    assert client.patch("/api/page-manager/pages/100000000000555", json={"link": "facebook.com/daily"}).status_code == 400


def test_changing_the_link_moves_the_page_its_admins_history_and_working_accounts(env):
    env["account"]("a", "Ann", ANN, page_id=PAGE)
    library.create_page(PAGE, "Daily News")
    library.add_admin(PAGE, ANN)
    library.record_seen(PAGE, followers=1200, seen_at="2026-01-01T00:00:00Z")
    new = "100000000000777"
    assert pages.change_link(PAGE, f"https://www.facebook.com/profile.php?id={new}") == new
    assert library.get_page(PAGE) is None and library.get_page(new)["name"] == "Daily News"
    assert [row["uid"] for row in library.pages()[0]["admin_rows"]] == [ANN]
    assert [row["followers"] for row in library.follower_history(new)] == [1200]
    assert config(env, "a")["account"]["page_id"] == new
    assert pages.change_link(new, new) == new  # same ID: nothing moves
    library.create_page(OTHER, "Other")
    with pytest.raises(PageError):
        pages.change_link(new, OTHER)  # taken
    with pytest.raises(PageError):
        pages.change_link(new, "https://www.facebook.com/dailynews")  # username only


def test_candidates_say_where_each_identity_is(env):
    env["account"]("a", "Ann", ANN)
    env["account"]("b", "Bob", BOB, phone=True, page_id=PAGE)
    env["names"] = {CARA: "Cara", "61500000009": "Dee"}
    env["backups"] = {CARA: {"count": 2, "latest": 5.0, "sources": []}, BOB: {"count": 1, "latest": 1.0, "sources": []}}
    env["holders"] = [{"uid": "61500000009", "phone": "PHONE1", "user_id": 14}]
    rows = {row["uid"]: row for row in pages.candidates()}
    assert rows[ANN]["kind"] == "pc" and rows[ANN]["phone"] is None and rows[ANN]["backups"] == 0
    assert (rows[BOB]["kind"], rows[BOB]["phone"], rows[BOB]["phone_label"], rows[BOB]["page_id"], rows[BOB]["backups"]) == (
        "phone", "PHONE1", "Pixel 7", PAGE, 1)
    assert (rows[CARA]["kind"], rows[CARA]["name"], rows[CARA]["backups"]) == ("backup", "Cara", 2)
    assert (rows["61500000009"]["kind"], rows["61500000009"]["phone_label"], rows["61500000009"]["user"]) == (
        "on_phone", "Pixel 7", "user 14")


def test_candidates_list_every_phone_an_identity_was_on_and_which_are_connected(env):
    env["account"]("b", "Bob", BOB, phone=True)
    env["names"] = {CARA: "Cara"}
    env["history"] = {BOB: {"PHONE1", "OLDPHONE"}, CARA: {"OLDPHONE"}}
    env["connected"] = {"PHONE1"}
    rows = {row["uid"]: row for row in pages.candidates()}
    assert [(p["serial"], p["now"], p["connected"]) for p in rows[BOB]["phones"]] == [
        ("PHONE1", True, True), ("OLDPHONE", False, False)]
    assert rows[CARA]["kind"] == "backup" and [p["serial"] for p in rows[CARA]["phones"]] == ["OLDPHONE"]


# --- phase 2: what warming visits read -------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def snapshot(url=None, name="Daily News", followers=1500):
    value = {"kind": "page", "name": name, "followers": followers}
    if url:
        value["profile_url"] = url
    return value


def test_the_page_id_or_username_comes_from_the_profile_address():
    read = facebook_page.address_identity
    assert read(f"https://www.facebook.com/profile.php?id={PAGE}") == {"page_id": PAGE}
    assert read(f"https://web.facebook.com/profile.php?id={PAGE}&sk=about") == {"page_id": PAGE}
    assert read(f"https://www.facebook.com/people/Daily-News/{PAGE}/") == {"page_id": PAGE}
    assert read(f"https://www.facebook.com/{PAGE}") == {"page_id": PAGE}
    assert read("https://www.facebook.com/dailynews.kh/") == {"username": "dailynews.kh"}
    for nothing in ("https://www.facebook.com/me", "https://www.facebook.com/", "https://www.facebook.com/groups/1",
                    "https://www.facebook.com/profile.php", "https://evil.example/profile.php?id=123456",
                    "https://facebook.com.evil.example/x", None, 42):
        assert read(nothing) == {}


def test_a_personal_profile_address_is_never_kept():
    assert facebook_page.sanitize({"kind": "personal", "name": "Ann",
                                   "profile_url": f"https://www.facebook.com/profile.php?id={PAGE}"}) is None


def test_a_visit_links_an_account_without_a_page_and_adds_the_page(env):
    env["account"]("acc_ann", "Ann", ANN)
    saved = facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={PAGE}"), now=NOW)
    assert saved["page_id"] == PAGE
    assert config(env, "acc_ann")["account"]["page_id"] == PAGE
    page = library.get_page(PAGE)
    assert (page["name"], page["source"], page["followers"]) == ("Daily News", library.SEEN, 1500)
    admin = page_of()["admins"][0]
    assert (admin["uid"], admin["source"], admin["last_seen"]) == (ANN, library.SEEN, NOW.timestamp())


def test_readings_are_idempotent_and_build_a_follower_history(env):
    env["account"]("acc_ann", "Ann", ANN)
    url = f"https://www.facebook.com/profile.php?id={PAGE}"
    for days, followers in ((0, 1500), (3, 1600), (3, 1600)):
        facebook_page.record("acc_ann", snapshot(url, followers=followers), now=NOW + timedelta(days=days))
    assert len(library.pages()) == 1
    assert len(page_of()["admins"]) == 1
    assert [row["followers"] for row in library.follower_history(PAGE)] == [1500, 1600]
    assert library.get_page(PAGE)["followers"] == 1600
    assert page_of()["admins"][0]["last_seen"] == (NOW + timedelta(days=3)).timestamp()


def test_a_name_the_person_gave_is_kept_and_a_placeholder_is_replaced(env):
    env["account"]("acc_ann", "Ann", ANN)
    env["account"]("acc_bob", "Bob", BOB)
    library.create_page(PAGE, "Our news Page")
    facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={PAGE}"), now=NOW)
    assert library.get_page(PAGE)["name"] == "Our news Page"
    facebook_page.record("acc_bob", {"kind": "page", "followers": 10,
                                     "profile_url": f"https://www.facebook.com/profile.php?id={OTHER}"}, now=NOW)
    assert library.get_page(OTHER)["name"] == f"Page {OTHER}"
    facebook_page.record("acc_bob", snapshot(f"https://www.facebook.com/profile.php?id={OTHER}", name="Sports"),
                         now=NOW + timedelta(days=1))
    assert library.get_page(OTHER)["name"] == "Sports"


def test_an_account_showing_another_page_keeps_its_working_page(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("acc_ann", "Ann", ANN, page_id=PAGE)
    facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={OTHER}"), now=NOW)
    assert config(env, "acc_ann")["account"]["page_id"] == PAGE
    assert library.get_page(OTHER) is None
    assert page_of()["admins"][0]["account"]["shows_other_page"] == OTHER
    assert page_of()["followers"] is None  # the count read on the other Page is not this Page's


def test_a_username_links_only_to_the_one_known_page_with_it(env):
    env["account"]("acc_ann", "Ann", ANN)
    facebook_page.record("acc_ann", snapshot("https://www.facebook.com/dailynews.kh"), now=NOW)
    assert "page_id" not in config(env, "acc_ann")["account"]  # no ID, no known Page: nothing is created
    assert library.pages() == []
    library.create_page(PAGE, "Daily News", username="DailyNews.kh")
    facebook_page.record("acc_ann", snapshot("https://www.facebook.com/dailynews.kh"), now=NOW)
    assert config(env, "acc_ann")["account"]["page_id"] == PAGE


def test_an_account_without_a_uid_is_linked_and_a_detached_one_is_not(env):
    env["account"]("acc_cara", "Cara")
    env["account"]("acc_dan", "Dan", DAN, phone=True, detached=True)
    url = f"https://www.facebook.com/profile.php?id={PAGE}"
    facebook_page.record("acc_cara", snapshot(url), now=NOW)
    facebook_page.record("acc_dan", snapshot(url), now=NOW)
    assert config(env, "acc_cara")["account"]["page_id"] == PAGE
    assert "page_id" not in config(env, "acc_dan")["account"]
    page = page_of()
    assert [admin["account"]["profile_id"] for admin in page["admins"]] == ["acc_cara"]
    assert page["admins"][0]["listed"] is False


def test_page_manager_failing_never_loses_the_reading(env, monkeypatch):
    env["account"]("acc_ann", "Ann", ANN)
    monkeypatch.setattr(pages, "record_reading", lambda *args: (_ for _ in ()).throw(RuntimeError("db locked")))
    saved = facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={PAGE}"), now=NOW)
    assert saved["page_id"] == PAGE and facebook_page.load("acc_ann")["page_id"] == PAGE


def test_the_follower_history_api(env):
    env["account"]("acc_ann", "Ann", ANN)
    facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={PAGE}"), now=NOW)
    app = FastAPI()
    app.include_router(router)
    rows = TestClient(app).get(f"/api/page-manager/pages/{PAGE}/followers").json()
    assert [(row["followers"], row["profile_id"]) for row in rows] == [(1500, "acc_ann")]


# --- phase 3: Page health --------------------------------------------------------------------------

def codes(page):
    return [issue["code"] for issue in page["health"]["issues"]]


def test_health_is_danger_with_no_live_admin_and_a_warning_with_one(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("acc_bob", "Bob", BOB, page_id=PAGE, hold=True)
    assert (page_of()["health"]["level"], codes(page_of())) == ("danger", ["no_live_admin"])
    env["account"]("acc_ann", "Ann", ANN, page_id=PAGE)
    assert (page_of()["health"]["level"], codes(page_of())) == ("warning", ["few_live_admins"])
    library.update_page(PAGE, {"status": "archived"})
    assert page_of()["health"] == {"level": "ok", "issues": []}


def test_live_admins_behind_one_proxy_or_on_one_phone_are_not_spread(env):
    library.create_page(PAGE, "Daily News")
    env["account"]("acc_ann", "Ann", ANN, page_id=PAGE, proxy="px1")
    env["account"]("acc_bob", "Bob", BOB, page_id=PAGE, proxy="px1")
    assert codes(page_of()) == ["same_proxy"] and "1.2.3.4" in page_of()["health"]["issues"][0]["text"]
    env["account"]("acc_cara", "Cara", CARA, page_id=PAGE)  # no proxy: spread again
    assert page_of()["health"]["level"] == "ok"

    library.create_page(OTHER, "Sports")
    env["account"]("acc_p1", "P1", "61500000005", page_id=OTHER, phone=True)
    env["account"]("acc_p2", "P2", "61500000006", page_id=OTHER, phone=True)
    assert codes(page_of(OTHER)) == ["same_phone"]


def test_a_live_admin_not_seen_for_a_week_is_pointed_out(env, monkeypatch):
    library.create_page(PAGE, "Daily News")
    env["account"]("acc_ann", "Ann", ANN, page_id=PAGE)
    env["account"]("acc_cara", "Cara", CARA, page_id=PAGE)
    library.admin_seen(PAGE, ANN, NOW.timestamp())
    library.admin_seen(PAGE, CARA, NOW.timestamp())
    monkeypatch.setattr(pages.time, "time", lambda: (NOW + timedelta(days=6)).timestamp())
    assert page_of()["health"]["level"] == "ok"
    library.admin_seen(PAGE, CARA, (NOW + timedelta(days=5)).timestamp())
    monkeypatch.setattr(pages.time, "time", lambda: (NOW + timedelta(days=8)).timestamp())
    assert codes(page_of()) == ["not_seen"] and "Ann" in page_of()["health"]["issues"][0]["text"]


# --- Pages whose link is not known yet -------------------------------------------------------------

def test_a_page_without_a_link_gets_a_local_id_and_keeps_admins(env):
    env["account"]("a", "Heritage Daily", ANN, phone=True, reading={"name": "Heritage Daily", "followers": 28})
    assert [s["name"] for s in pages.overview()["suggestions"]] == ["Heritage Daily"]
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    created = client.post("/api/page-manager/pages", json={"name": "Heritage Daily", "followers": 28, "profile_ids": ["a"]})
    assert created.status_code == 200
    local = created.json()["page_id"]
    assert library.is_local(local) and config(env, "a")["account"]["page_id"] == local
    assert client.post(f"/api/page-manager/pages/{local}/admins", json={"uid": BOB}).status_code == 200
    page = page_of(local)
    assert {admin["uid"] for admin in page["admins"]} == {ANN, BOB}
    assert pages.overview()["suggestions"] == []  # saved: no longer only a name
    assert not library.is_local(PAGE) and not library.is_local("unlinked-x")
    # A local ID is never taken for a link the person pastes.
    with pytest.raises(PageError):
        library.parse_page_id(local)


def test_adding_the_link_moves_a_local_page_with_its_admins_and_accounts(env):
    env["account"]("a", "Heritage Daily", ANN, page_id=None)
    local = library.create_page("", "Heritage Daily")["page_id"]
    pages.set_working_page("a", local)
    library.add_admin(local, BOB)
    assert pages.change_link(local, f"https://www.facebook.com/profile.php?id={PAGE}") == PAGE
    assert library.get_page(local) is None
    assert {row["uid"] for row in library.pages()[0]["admin_rows"]} == {ANN, BOB}
    assert config(env, "a")["account"]["page_id"] == PAGE


def test_a_visit_gives_a_local_page_its_id(env):
    local = library.create_page("", "Daily News")["page_id"]
    env["account"]("acc_ann", "Ann", ANN, page_id=local)
    env["account"]("acc_bob", "Bob", BOB, page_id=local, phone=True)
    facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={PAGE}"), now=NOW)
    assert library.get_page(local) is None and library.get_page(PAGE)["name"] == "Daily News"
    assert config(env, "acc_ann")["account"]["page_id"] == PAGE
    assert config(env, "acc_bob")["account"]["page_id"] == PAGE  # every account working as it follows
    assert {admin["uid"] for admin in page_of()["admins"]} == {ANN, BOB}
    assert [row["followers"] for row in library.follower_history(PAGE)] == [1500]


def test_a_visit_showing_another_name_or_a_known_page_does_not_move_a_local_page(env):
    local = library.create_page("", "Daily News")["page_id"]
    env["account"]("acc_ann", "Ann", ANN, page_id=local)
    facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={PAGE}", name="Sports Hub"), now=NOW)
    assert library.get_page(local) and library.get_page(PAGE) is None
    assert config(env, "acc_ann")["account"]["page_id"] == local
    library.create_page(OTHER, "Daily News")
    facebook_page.record("acc_ann", snapshot(f"https://www.facebook.com/profile.php?id={OTHER}"), now=NOW)
    assert library.get_page(local) and config(env, "acc_ann")["account"]["page_id"] == local
