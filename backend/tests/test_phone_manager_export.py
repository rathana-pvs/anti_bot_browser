import pytest

from backend.modules.phone_manager import library


@pytest.fixture
def stored(tmp_path):
    library.reset_for_tests(tmp_path / "library")
    staged = tmp_path / "staged.tar.gz"
    staged.write_bytes(b"archive")
    origin = {"phone": "PIXEL", "user_id": 11}
    return library.register("job1", staged, origin, identity_uid="61500000000001")


def test_export_copies_archives_without_overwriting(stored, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    first = library.export_backups([stored["id"], "nope"], out)
    assert first["missing"] == ["nope"]
    [exported] = first["exported"]
    assert exported["path"] == str(out / f"61500000000001-{stored['filename']}")
    second = library.export_backups([stored["id"]], out)["exported"][0]["path"]
    assert second.endswith(" (2).tar.gz")
    assert (out / f"61500000000001-{stored['filename']}").read_bytes() == b"archive"
    # The library keeps its own copy.
    assert library.archive_path(stored).read_bytes() == b"archive"


def test_export_needs_an_existing_folder(stored, tmp_path):
    with pytest.raises(ValueError, match="folder that exists"):
        library.export_backups([stored["id"]], tmp_path / "missing")
    with pytest.raises(ValueError):
        library.export_backups([stored["id"]], library.Path("relative"))


def test_export_reports_progress(stored, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    seen = []
    library.export_backups([stored["id"]], out, seen.append)
    assert seen[0] == {"done": 0, "total": 1, "current": None, "bytes_done": 0, "bytes_total": 7}
    assert seen[-1]["done"] == 1 and seen[-1]["bytes_done"] == 7 and seen[-1]["current"] is None


def test_export_route_runs_in_the_background(stored, tmp_path):
    import time
    from fastapi import HTTPException
    from backend.modules.phone_manager import router
    out = tmp_path / "out"
    out.mkdir()
    started = router.export_backups(router.ExportBackupsRequest(ids=[stored["id"]], folder=str(out)))
    assert started["state"] == "running"
    for _ in range(100):
        status = router.export_status(started["id"])
        if status["state"] != "running":
            break
        time.sleep(0.02)
    assert status["state"] == "done" and len(status["exported"]) == 1
    with pytest.raises(HTTPException) as error:
        router.export_backups(router.ExportBackupsRequest(ids=[stored["id"]], folder=str(tmp_path / "missing")))
    assert error.value.status_code == 400
