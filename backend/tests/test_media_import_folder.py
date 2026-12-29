from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import media


def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "SHARED_MEDIA_DIR", tmp_path / "shared")
    app = FastAPI()
    app.include_router(media.router)
    return TestClient(app)


def test_folder_import_copies_only_the_videos_in_name_order(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    folder = tmp_path / "videos"
    (folder / "nested").mkdir(parents=True)
    for name in ("b.MP4", "a.mov", "c.webm", "notes.txt", ".hidden.mp4"):
        (folder / name).write_bytes(b"x")
    (folder / "empty.mp4").write_bytes(b"")
    (folder / "nested" / "d.mp4").write_bytes(b"x")

    res = client.post("/api/media/import-folder", json={"folder": str(folder)})
    assert res.status_code == 200, res.text
    body = res.json()
    assert [f["original_name"] for f in body["files"]] == ["a.mov", "b.MP4", "c.webm"]
    assert all(f["type"] == "reel" for f in body["files"])
    assert body["skipped"] == 2  # notes.txt and the empty video
    assert sorted(p.name.split("_", 1)[1] for p in (tmp_path / "shared").iterdir()) == ["a.mov", "b.MP4", "c.webm"]


def test_folder_import_refuses_a_missing_or_videoless_folder(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert client.post("/api/media/import-folder", json={"folder": str(tmp_path / "nope")}).status_code == 400
    assert client.post("/api/media/import-folder", json={"folder": ""}).status_code == 400
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "p.jpg").write_bytes(b"x")
    res = client.post("/api/media/import-folder", json={"folder": str(tmp_path / "photos")})
    assert res.status_code == 400 and "No MP4" in res.json()["detail"]
