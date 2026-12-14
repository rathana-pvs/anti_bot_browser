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
    state = {"health": {}, "backups": {}, "names": {}}
    monkeypatch.setattr(pages, "_health", lambda: state["health"])
    monkeypatch.setattr(pages, "_backups", lambda: state["backups"])
    monkeypatch.setattr(pages, "_identity_names", lambda: state["names"])

    def account(profile_id, name, uid=None, *, page_id=None, phone=False, hold=False, detached=False, reading=None):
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
                                                        "account": acct}))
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


def test_an_identity_is_an_admin_of_a_page_once_and_keeps_a_known_role(env):
    library.create_page(PAGE, "Daily News")
    library.add_admin(PAGE, ANN, "editor")
    library.add_admin(PAGE, ANN)  # again, role unknown: keeps editor
    assert [(row["uid"], row["role"]) for row in library.pages()[0]["admin_rows"]] == [(ANN, "editor")]
    library.set_admin_role(PAGE, ANN, "admin")
    assert library.pages()[0]["admin_rows"][0]["role"] == "admin"
    with pytest.raises(PageError):
        library.add_admin(PAGE, "not-a-uid")
    with pytest.raises(PageError):
        library.add_admin(OTHER, ANN)
    with pytest.raises(PageError):
        library.add_admin(PAGE, BOB, "owner")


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
    env["account"]("a", "Ann", ANN, reading=reading)
    env["account"]("b", "Bob", BOB, reading={**reading, "name": "daily news", "followers": 1500})
    env["account"]("c", "Cara", CARA, reading={**reading, "name": "Other"})
    suggestions = pages.overview()["suggestions"]
    assert [(s["name"], len(s["accounts"]), s["followers"]) for s in suggestions] == [("Daily News", 2, 1500), ("Other", 1, 1200)]
    assert library.pages() == []

    library.create_page(PAGE, "Daily News")
    pages.set_working_page("a", PAGE)
    # b has no working Page yet: still suggested, pointing to the Page with the same name.
    assert [(s["name"], s["matching_pages"]) for s in pages.overview()["suggestions"]] == [("daily news", [PAGE]), ("Other", [])]
    assert page_of()["followers"] == 1200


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
    assert client.post(f"/api/page-manager/pages/{PAGE}/admins", json={"uid": CARA, "role": "editor"}).status_code == 200
    assert client.patch(f"/api/page-manager/pages/{PAGE}/admins/{CARA}", json={"role": "boss"}).status_code == 400
    assert client.delete(f"/api/page-manager/pages/{PAGE}/admins/{CARA}").status_code == 200
    assert client.put("/api/page-manager/accounts/a/page", json={"page_id": None}).json() == {"profile_id": "a", "page_id": None}
    accounts = {row["profile_id"]: row for row in client.get("/api/page-manager/accounts").json()}
    assert accounts["a"]["page_id"] is None and accounts["b"]["page_id"] == PAGE
    assert {row["uid"] for row in client.get("/api/page-manager/candidates").json()} == {ANN, BOB}
