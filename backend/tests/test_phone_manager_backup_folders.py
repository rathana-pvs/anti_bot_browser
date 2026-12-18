"""Folders the person files Phone Manager backups into."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.modules.phone_manager import library
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)


@pytest.fixture
def stored(tmp_path):
    library.reset_for_tests(tmp_path / "library")
    records = []
    for number in (1, 2):
        staged = tmp_path / f"staged{number}.tar.gz"
        staged.write_bytes(b"archive")
        records.append(library.register(f"job{number}", staged, {"phone": "PIXEL", "user_id": 10 + number}))
    return records


def test_backups_move_between_folders_and_stay_when_one_is_deleted(stored):
    first, second = stored
    folder = library.create_folder("  Batch   A ")
    assert folder["name"] == "Batch A"
    assert library.move_backups([first["id"], "gone"], folder["id"]) == 1
    assert [(f["name"], f["backups"]) for f in library.folders()] == [("Batch A", 1)]
    assert {b["id"]: b["folder_id"] for b in library.listing()} == {first["id"]: folder["id"], second["id"]: None}
    assert library.delete_folder(folder["id"]) == 1
    assert library.folders() == []
    assert len(library.listing()) == 2 and all(b["folder_id"] is None for b in library.listing())


def test_folder_names_are_checked(stored):
    library.create_folder("Old")
    with pytest.raises(library.FolderError, match="already exists"):
        library.create_folder("old")
    with pytest.raises(library.FolderError, match="name"):
        library.create_folder("   ")
    other = library.create_folder("New")
    with pytest.raises(library.FolderError, match="already exists"):
        library.rename_folder(other["id"], "OLD")
    library.rename_folder(other["id"], "Newer")
    assert [f["name"] for f in library.folders()] == ["Newer", "Old"]
    with pytest.raises(library.FolderError):
        library.move_backups([stored[0]["id"]], "missing")


def test_folder_api_changes_the_revision(stored):
    app = FastAPI()
    module_registry.include_modules(app)
    api = TestClient(app)
    before = api.get("/api/phone-manager/backups/revision").json()["revision"]
    folder = api.post("/api/phone-manager/backup-folders", json={"name": "Shop"}).json()
    assert api.post("/api/phone-manager/backup-folders", json={"name": "shop"}).status_code == 400
    after = api.get("/api/phone-manager/backups/revision").json()["revision"]
    assert after != before
    assert api.post("/api/phone-manager/backups/move", json={"ids": [stored[1]["id"]], "folder_id": folder["id"]}).json() == {"moved": 1}
    assert [b["folder_id"] for b in api.get("/api/phone-manager/backups").json() if b["id"] == stored[1]["id"]] == [folder["id"]]
    assert api.patch(f"/api/phone-manager/backup-folders/{folder['id']}", json={"name": "Shop 2"}).status_code == 200
    assert api.delete(f"/api/phone-manager/backup-folders/{folder['id']}").json() == {"unfiled": 1}
    assert api.delete(f"/api/phone-manager/backup-folders/{folder['id']}").status_code == 404
