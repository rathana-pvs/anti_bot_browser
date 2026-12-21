"""The Library's export (text and ZIP) and the import's target folder and Library keys
(docs/PHONE_LIBRARY_PLAN.md, steps 4 and 5)."""
import io
import json
import zipfile

import pytest

from backend.modules.phone_manager import library, router as pm_router
from backend.tests.test_phone_manager_identity_import import BASE, backup, desktop, export_zip, import_zip  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_device_use")


@pytest.fixture
def no_device_use(monkeypatch):
    monkeypatch.setattr(pm_router, "_identity_use", lambda: {})
    monkeypatch.setattr(pm_router, "_pages_by_admin", lambda uids: {})
    monkeypatch.setattr(pm_router.identities, "account_attention", lambda remembered: ({}, set(), {}))


def _seed(desktop):
    """Two accounts from a ZIP, then filed, noted and marked in the Library."""
    data = export_zip("Ann|11111111|pw|a|b|c\nBen|22222222|p|w|\n", ("11111111.tgz", backup(b"ann")))
    assert import_zip(desktop, data)["state"] == "succeeded"
    folder = library.create_folder("Shop")
    library.move_identities(["11111111"], folder["id"])
    library.set_attention("11111111", True, "check email")
    library.set_identity_notes("11111111", "line one\nline two")
    return folder


def test_text_export_uses_the_columns_in_order_and_replaces_separators(desktop, tmp_path):
    _seed(desktop)
    result = desktop.post(f"{BASE}/identities/export/text", json={
        "uids": ["22222222", "11111111"], "columns": ["uid", "name", "notes", "folder", "attention", "password", "extra"],
        "header": True}).json()
    assert result["accounts"] == 2 and result["replaced"] == 1  # the note's line break
    assert result["content"].splitlines() == [
        "UID|Name|Note|Folder|Attention|Password|Extra saved fields",
        "22222222|Ben||||p|",
        "11111111|Ann|line one line two|Shop|check email|pw|b|c"]
    written = desktop.post(f"{BASE}/identities/export/text", json={"uids": ["11111111"], "folder": str(tmp_path)}).json()
    assert open(written["path"], encoding="utf-8").read() == "Ann|11111111|pw|a\n"
    assert desktop.post(f"{BASE}/identities/export/text", json={"uids": ["11111111"], "columns": ["nope"]}).status_code == 400
    for folder in (str(tmp_path / "missing"), "relative/folder"):
        assert desktop.post(f"{BASE}/identities/export/text", json={"uids": ["11111111"], "folder": folder}).status_code == 400
        assert desktop.post(f"{BASE}/identities/export/zip", json={"uids": ["11111111"], "folder": folder}).status_code == 400


def test_a_zip_export_imports_back_with_folders_notes_marks_and_backups(desktop, tmp_path):
    _seed(desktop)
    out = tmp_path / "out"
    out.mkdir()
    run = desktop.post(f"{BASE}/identities/export/zip", json={"uids": ["11111111", "22222222"], "folder": str(out)}).json()
    for _ in range(200):
        state = desktop.get(f"{BASE}/backups/export/{run['id']}").json()
        if state["state"] != "running":
            break
        import time
        time.sleep(0.02)
    assert state["state"] == "done" and state["backups"] == 1 and state["missing"] == []
    with zipfile.ZipFile(state["path"]) as bundle:
        assert sorted(bundle.namelist()) == ["11111111.tgz", "accounts.json"]
        accounts = json.loads(bundle.read("accounts.json"))
        exported = bundle.read("11111111.tgz")
    assert accounts[0] == {"name": "Ann", "uid": "11111111", "password": "pw", "2fa": "a", "extra_1": "b", "extra_2": "c",
                           "folder": "Shop", "notes": "line one\nline two", "attention": "check email"}
    assert accounts[1] == {"name": "Ben", "uid": "22222222", "password": "p", "2fa": "w", "extra_1": ""}
    assert exported == backup(b"ann")
    assert not list(out.glob("*.part"))

    # Into a fresh library: the same accounts, in the same folder, with the note and the mark.
    library.reset_for_tests(tmp_path / "fresh")
    assert import_zip(desktop, open(state["path"], "rb").read())["state"] == "succeeded"
    rows = {row["uid"]: row for row in library.identities()}
    [folder] = library.folders()
    assert folder["name"] == "Shop" and rows["11111111"]["folder_id"] == folder["id"]
    assert (rows["11111111"]["notes"], rows["11111111"]["attention_note"]) == ("line one\nline two", "check email")
    assert rows["11111111"]["latest_backup_id"] and rows["22222222"]["latest_backup_id"] is None
    assert library.credentials("11111111")["extra"] == ["b", "c"]


def test_the_import_can_file_every_account_in_a_chosen_folder(desktop):
    folder = library.create_folder("March")
    response = desktop.post(f"{BASE}/identities/import?folder_id={folder['id']}", content=export_zip("A|33333333\nB|44444444\n"),
                            headers={"content-type": "application/zip"})
    assert response.status_code == 202
    from backend.tests.test_phone_manager_capture import wait_finished
    assert wait_finished(response.json()["id"])["state"] == "succeeded"
    assert {row["uid"]: row["folder_id"] for row in library.identities()} == {"33333333": folder["id"], "44444444": folder["id"]}
    assert desktop.post(f"{BASE}/identities/import?folder_id=gone", content=export_zip("A|55555555\n"),
                        headers={"content-type": "application/zip"}).status_code == 404


def test_a_mark_or_note_from_a_zip_never_replaces_what_is_there(desktop):
    _seed(desktop)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as bundle:
        bundle.writestr("accounts.json", json.dumps([{"uid": "11111111", "notes": "other", "attention": "Marked", "folder": "New"}]))
    assert import_zip(desktop, data.getvalue())["state"] == "succeeded"
    row = next(row for row in library.identities() if row["uid"] == "11111111")
    assert (row["notes"], row["attention_note"]) == ("line one\nline two", "check email")
    # The folder named in the ZIP is made and used.
    assert {f["name"] for f in library.folders()} == {"Shop", "New"}
