"""Set up account makes a user's account from the login the phone showed, without signing in."""
import pytest
from fastapi import HTTPException

from backend.modules.page_manager import library as page_library, pages
from backend.modules.phone_manager import identities, jobs, router, set_up_account
from backend.services import android_devices

UID = "61585519291058"


@pytest.fixture
def phone(monkeypatch):
    state = {"linked": None, "held": {"uid": UID, "name": "Baeha Sijabat"}, "owner": None, "pages": [], "imported": [],
             "working": [], "agent": None, "groups": []}
    monkeypatch.setattr(android_devices, "canonical_serial", lambda serial: serial)
    monkeypatch.setattr(android_devices, "load_store", lambda: {"devices": {"PIXEL": {"last_scan": {"users": [
        {"user_id": 0, "user_serial": 0}, {"user_id": 22, "user_serial": 30, "agent": state["agent"]}, {"user_id": 23, "user_serial": None}]}}}})
    monkeypatch.setattr(jobs, "linked_account", lambda phone, user_id, serial: state["linked"])
    monkeypatch.setattr(identities, "identity_on_user", lambda phone, user_id, serial: state["held"])
    monkeypatch.setattr(identities, "active_account_with", lambda uid, except_profile=None: state["owner"])

    def import_user(serial, user_id, name, *, require_proxy=False, group=""):
        state["imported"].append((serial, user_id, name, require_proxy))
        state["groups"].append(group)
        return {"id": "profile_100", "name": "Baeha Sijabat"}
    monkeypatch.setattr(android_devices, "import_user", import_user)
    monkeypatch.setattr(page_library, "pages_by_admin", lambda uids: {UID: state["pages"]})
    monkeypatch.setattr(pages, "set_working_page", lambda profile_id, page_id: state["working"].append((profile_id, page_id)))
    return state


def test_it_creates_the_account_named_from_facebook_with_a_proxy_and_its_page(phone):
    phone["pages"] = [{"page_id": "123456", "name": "World Buzz"}]
    result = set_up_account.set_up("PIXEL", 22)
    assert phone["imported"] == [("PIXEL", 22, "", True)]
    assert result == {"profile": {"id": "profile_100", "name": "Baeha Sijabat"}, "page_id": "123456"}
    assert phone["working"] == [("profile_100", "123456")]


def test_with_several_pages_none_is_picked(phone):
    phone["pages"] = [{"page_id": "1", "name": "A"}, {"page_id": "2", "name": "B"}]
    assert set_up_account.set_up("PIXEL", 22)["page_id"] is None and phone["working"] == []


def test_setup_reports_unavailable_proxy_to_the_desktop(phone, monkeypatch):
    def no_proxy(*args, **kwargs):
        raise android_devices.PhoneProxyUnavailable("No eligible phone proxy has room.")

    monkeypatch.setattr(android_devices, "import_user", no_proxy)
    with pytest.raises(HTTPException) as error:
        router.set_up_account_for_user("PIXEL", 22)

    assert error.value.status_code == 409
    assert error.value.detail == {"code": "phone_proxy_unavailable", "error": "No eligible phone proxy has room."}
    assert phone["working"] == []


def test_existing_companion_account_can_be_relinked_for_normal_setup(phone):
    phone["held"] = None
    phone["agent"] = {"readable": True, "account": {"profile_id": "removed_profile", "name": "PIX01", "group": "Phones"}}
    result = set_up_account.set_up("PIXEL", 22)
    assert phone["imported"] == [("PIXEL", 22, "PIX01", True)]
    assert phone["groups"] == ["Phones"]
    assert result["page_id"] is None
    assert phone["working"] == []


def test_unreadable_or_empty_companion_data_is_not_an_existing_account(phone):
    phone["held"] = None
    phone["agent"] = {"readable": False, "account": {"profile_id": "old", "name": "Old"}}
    with pytest.raises(jobs.AdmissionRefused, match="No Facebook login"):
        set_up_account.set_up("PIXEL", 22)
    phone["agent"] = {"readable": True, "account": {"profile_id": None}}
    with pytest.raises(jobs.AdmissionRefused, match="No Facebook login"):
        set_up_account.set_up("PIXEL", 22)
    assert phone["imported"] == []


@pytest.mark.parametrize("change, user_id, message", [
    ({"held": None}, 22, "No Facebook login"),
    ({"held": {"uid": None, "name": None}}, 22, "No Facebook login"),
    ({"linked": {"profile_id": "profile_9"}}, 22, "already has an account"),
    ({"owner": {"profile_id": "profile_9", "name": "Old"}}, 22, "already the account \"Old\""),
    ({}, 0, "control user"),
    ({}, 23, "Scan the phone again"),
    ({}, 40, "not found in the last scan"),
])
def test_it_refuses_users_it_can_not_set_up(phone, change, user_id, message):
    phone.update(change)
    with pytest.raises(jobs.AdmissionRefused, match=message):
        set_up_account.set_up("PIXEL", user_id)
    assert phone["imported"] == []
