"""Account notes are kept on the Facebook identity, so backups and the next account of it show them."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.modules.phone_manager import library
from backend.modules.phone_manager.router import router
from backend.services import android_devices

ANN = "61500000001"


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    root.mkdir()
    monkeypatch.setattr(android_devices, "PROFILES_DIR", root)
    return root


def write_account(root, profile_id, **account):
    (root / profile_id).mkdir()
    (root / profile_id / "config.json").write_text(json.dumps({"id": profile_id, "name": profile_id, "account": account}))


def account_of(root, profile_id):
    return json.loads((root / profile_id / "config.json").read_text())["account"]


def test_a_note_is_kept_on_the_identity_and_on_its_backups(tmp_path):
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(b"x")
    backup = library.register("job-1", archive, {"phone": "P", "user_id": 10}, identity_uid=ANN)
    assert library.listing()[0]["identity_notes"] == ""
    assert library.set_identity_notes(ANN, "  checkpoint on 12 Dec  ")
    assert library.identity_notes(ANN) == "checkpoint on 12 Dec"
    assert library.listing()[0] == {**library.listing()[0], "id": backup["id"], "identity_notes": "checkpoint on 12 Dec"}
    assert not library.set_identity_notes(ANN, "other", only_if_empty=True)
    assert library.identity_notes(ANN) == "checkpoint on 12 Dec"


def test_saving_the_note_updates_every_account_that_is_the_identity(profiles):
    write_account(profiles, "pc1", facebook_uid=ANN, notes="old")
    write_account(profiles, "phone1", facebook_uid=ANN)
    write_account(profiles, "other", facebook_uid="61500000002", notes="keep")
    client = TestClient(FastAPI())
    client.app.include_router(router)
    response = client.put(f"/api/phone-manager/identities/{ANN}/notes", json={"notes": "uses Ann's SIM"})
    assert response.status_code == 200
    assert sorted(response.json()["accounts"]) == ["pc1", "phone1"]
    assert account_of(profiles, "pc1")["notes"] == account_of(profiles, "phone1")["notes"] == "uses Ann's SIM"
    assert account_of(profiles, "other")["notes"] == "keep"
    assert library.identity_notes(ANN) == "uses Ann's SIM"
    assert client.put("/api/phone-manager/identities/abc/notes", json={"notes": "x"}).status_code == 400


def test_an_account_learning_its_identity_takes_the_kept_note(profiles):
    library.set_identity_notes(ANN, "remembered")
    write_account(profiles, "new")
    assert android_devices.set_facebook_uid("new", ANN)
    assert account_of(profiles, "new") == {"facebook_uid": ANN, "notes": "remembered"}


def test_an_accounts_own_note_becomes_the_identitys_first_note(profiles):
    write_account(profiles, "acct", notes="mine")
    assert android_devices.set_facebook_uid("acct", ANN)
    assert library.identity_notes(ANN) == "mine"
    write_account(profiles, "second", notes="another")
    assert android_devices.set_facebook_uid("second", ANN)
    assert library.identity_notes(ANN) == "mine"  # a note already kept is not replaced
    assert account_of(profiles, "second")["notes"] == "another"
