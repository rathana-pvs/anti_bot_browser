import json

import pytest

from backend.services import container_files


@pytest.fixture
def account(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    (root / "profile_001").mkdir(parents=True)
    (root / "profile_001" / "config.json").write_text("{}")
    monkeypatch.setattr(container_files, "PROFILES_DIR", root)
    monkeypatch.setattr(container_files, "is_android_profile", lambda _id: False)
    state = {"status": "running"}
    monkeypatch.setattr(container_files, "_status", lambda _id: state["status"])
    return state


class FakeDocker:
    def __init__(self, code=0, out="", err=""):
        self.calls, self.code, self.out, self.err = [], code, out, err
        self.received = b""

    def __call__(self, cmd, stdin, timeout):
        self.calls.append(cmd)
        if stdin is not None:
            self.received = stdin.read()
        return self.code, self.out, self.err


def test_copy_streams_file_as_browser_user(account, tmp_path):
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF-1.4 data")
    docker = FakeDocker(out=json.dumps({"name": "report (1).pdf", "size_bytes": 13}) + "\n")
    saved = container_files.copy_file("profile_001", doc, "C:\\Users\\me\\report.pdf", run=docker)
    assert saved["name"] == "report (1).pdf" and saved["size_bytes"] == 13
    cmd = docker.calls[0]
    assert cmd[:6] == ["docker", "exec", "-i", "-u", "chromeuser", "isolated_profile_001"]
    assert cmd[-1] == "report.pdf"
    assert docker.received == b"%PDF-1.4 data"


def test_copy_needs_a_running_browser(account, tmp_path):
    doc = tmp_path / "a.txt"
    doc.write_text("x")
    account["status"] = "stopped"
    with pytest.raises(container_files.ContainerFileError, match="isn't running"):
        container_files.copy_file("profile_001", doc, "a.txt", run=FakeDocker())
    account["status"] = "paused"
    with pytest.raises(container_files.ContainerFileError, match="paused"):
        container_files.copy_file("profile_001", doc, "a.txt", run=FakeDocker())


def test_copy_refuses_empty_file_and_phone_accounts(account, tmp_path, monkeypatch):
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        container_files.copy_file("profile_001", empty, "empty.bin", run=FakeDocker())
    monkeypatch.setattr(container_files, "is_android_profile", lambda _id: True)
    with pytest.raises(ValueError, match="phone"):
        container_files.list_files("profile_001", run=FakeDocker())


def test_unknown_account(account):
    with pytest.raises(container_files.FileNotFound):
        container_files.list_files("../etc", run=FakeDocker())
    with pytest.raises(container_files.FileNotFound):
        container_files.list_files("profile_999", run=FakeDocker())


def test_list_stopped_browser_is_empty_without_docker(account):
    account["status"] = "stopped"
    docker = FakeDocker()
    assert container_files.list_files("profile_001", run=docker)["running"] is False
    assert docker.calls == []


def test_list_sorts_newest_first(account):
    files = [{"name": "a.png", "size_bytes": 1, "modified_at": "2026-01-01T00:00:00+00:00"},
             {"name": "b.png", "size_bytes": 2, "modified_at": "2026-02-01T00:00:00+00:00"}]
    listing = container_files.list_files("profile_001", run=FakeDocker(out=json.dumps(files)))
    assert [item["name"] for item in listing["files"]] == ["b.png", "a.png"]


def test_remove_rejects_paths_and_reports_missing(account):
    for bad in ("../x", "a/b", ".hidden", ""):
        with pytest.raises(container_files.FileNotFound):
            container_files.remove_file("profile_001", bad, run=FakeDocker())
    with pytest.raises(container_files.FileNotFound):
        container_files.remove_file("profile_001", "gone.png", run=FakeDocker(code=3))
    assert container_files.remove_file("profile_001", "photo.png", run=FakeDocker()) == {"removed": "photo.png"}


def test_safe_name():
    assert container_files.safe_name("/tmp/../My photo.JPG") == "My photo.JPG"
    assert container_files.safe_name("..secret") == "secret"
    assert container_files.safe_name("a\x00b\nc.txt") == "a_b_c.txt"
    assert container_files.safe_name("") == "file"
    assert len(container_files.safe_name("x" * 300 + ".png").encode()) <= 200


def test_copy_local_file_needs_existing_absolute_path(account, tmp_path):
    with pytest.raises(ValueError):
        container_files.copy_local_file("profile_001", "relative.txt", run=FakeDocker())
    with pytest.raises(ValueError, match="could not be found"):
        container_files.copy_local_file("profile_001", str(tmp_path / "nope.txt"), run=FakeDocker())
