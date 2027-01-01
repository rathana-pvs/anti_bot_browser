"""Phase 3 of the mini app plan: restoring a backup into an Android user.

The fake phone keeps each user's Facebook files, so the tests check byte for byte what ends up on a
user after a restore, a rolled-back restore and a failed rollback. The job tests use stand-in
worker processes, as the capture tests do."""
import gzip
import hashlib
import io
import json
import shlex
import sqlite3
import tarfile
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import hybrid_library, identities, jobs, library
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)
from backend.modules.phone_manager.operations import restore as restore_op
from backend.services import account_hold, android_devices, android_ownership
from backend.services.adb_client import AdbError
from backend.tests.test_phone_manager_capture import USB, FakePhone, as_the_phone_parses, fake_worker, run_script, no_progress, wait_finished

PACKAGE = restore_op.PACKAGE
CONTEXT = "u:object_r:app_data_file:s0:c512,c768"
# The user's previous data: a logged-in account, so its "Before restore" backup is kept.
OLD = {"databases/old_db": b"old account", "shared_prefs/old.xml": b"<old/>",
       "shared_prefs/authentication.xml": b'<map><string name="uid">61500000099</string></map>'}
NEW = {"databases/new_db": b"new account", "shared_prefs/new.xml": b"<new/>", "files/f/x.bin": b"\x00\x01"}


def hybrid_archive(files: dict[str, bytes], *, prefix=f"data/data/{PACKAGE}/", extra=()) -> bytes:
    """A gzipped tar like the phone backup. The gzip mtime is fixed so the same files always give
    the same bytes; with the default (now), two calls a second apart differ in header bytes 4-7."""
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w|") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(prefix + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name in extra:
            info = tarfile.TarInfo(name)
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    return raw.getvalue()


def archive_files(path: Path) -> dict[str, bytes]:
    with tarfile.open(path) as tar:
        return {member.name[len(f"data/data/{PACKAGE}/"):]: tar.extractfile(member).read()
                for member in tar if member.isfile()}


class FilesPhone(FakePhone):
    """FakePhone plus each user's Facebook files and the staging area, driven by the same shell
    commands the restore sends."""

    def __init__(self, files=None, **kwargs):
        super().__init__(**kwargs)
        self.fs: dict[int, dict[str, bytes]] = {11: dict(OLD if files is None else files), 10: {}, 12: {}}
        # Top folders that exist on a user but hold no file (a freshly cleaned or reinstalled user).
        self.empty_tops: dict[int, set[str]] = {}
        self.remote: dict[str, bytes] = {}
        self.fail_extract = 0          # the next N payload extractions fail
        self.corrupt_after_extract = 0  # the next N extractions write a wrong byte
        self.fail_swap = 0             # the next N swaps fail after removing the old folders
        self.facebook_writes = False   # Facebook runs while the backup is staged and changes its files
        self.installed = {10, 11, 12}
        self.facebook_on_phone = True
        self.setup_done = {10, 11, 12}

    @staticmethod
    def _user(path: str) -> int:
        return int(path.split("/")[3])

    def package_installed(self, serial, user_id, package):
        return user_id in self.installed

    def package_on_phone(self, serial, package):
        return self.facebook_on_phone

    def install_existing(self, serial, user_id, package):
        self.calls.append(("install_existing", user_id))
        self.installed.add(user_id)

    def setting(self, serial, namespace, key, user_id=None):
        return "1" if key == "user_setup_complete" and user_id in self.setup_done else None

    def put_setting(self, serial, namespace, key, value, user_id=None):
        self.calls.append(("put_setting", key, value, user_id))
        if key == "user_setup_complete" and value == "1":
            self.setup_done.add(user_id)

    def pull(self, serial, remote, local, timeout=180):
        assert self.root
        Path(local).write_bytes(self.remote[remote])

    def push(self, serial, local, remote, timeout=60):
        self.calls.append(("push", remote))
        self.remote[remote] = Path(local).read_bytes()

    def shell(self, serial, *command, timeout=None):
        command = as_the_phone_parses(command)
        text = " ".join(command)
        if command[:3] == ("pm", "list", "packages"):
            self.calls.append(("shell", text))
            user = int(command[command.index("--user") + 1])
            return f"package:{PACKAGE} uid:{user * 100000 + 10123}"
        if command[:2] == ("stat", "-c"):
            assert len(command) == 4, f"stat got its format split apart: {command}"
            uid = self._user(command[-1]) * 100000 + 10123
            return command[2].replace("%u", str(uid)).replace("%g", str(uid))
        if command[:2] == ("ls", "-Zd"):
            return f"{CONTEXT} {command[-1]}"
        if command[0] == "sh":  # only the script after -c runs
            script = command[2] if len(command) > 2 else ""
            if "rm -rf " in script:
                return self._swap(script)
            if "test -d " not in script:
                return run_script(self, serial, script)
            path = script.split("test -d ")[1].split(" ")[0].strip("'")
            user, top = self._user(path), path.rsplit("/", 1)[1]
            present = any(name.startswith(top + "/") for name in self.fs[user]) or top in self.empty_tops.get(user, set())
            return "yes" if present else ""
        if command[0] == "tar" and command[1] == "-cf":
            self.calls.append(("snapshot", command[2]))
            data_dir, tops = command[command.index("-C") + 1], command[command.index("-C") + 2:]
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as tar:
                for name, data in sorted(self.fs[self._user(data_dir)].items()):
                    if name.split("/")[0] in tops:
                        info = tarfile.TarInfo(name)
                        info.size = len(data)
                        tar.addfile(info, io.BytesIO(data))
            self.remote[command[2]] = buffer.getvalue()
            return ""
        if command[0] == "tar" and command[1] == "-xzf":
            self.calls.append(("extract", command[2]))
            if self.fail_extract:
                self.fail_extract -= 1
                raise AdbError("tar: write error: No space left on device")
            user, into = self._user(command[-1]), self._rel(command[-1])
            with tarfile.open(fileobj=io.BytesIO(self.remote[command[2]])) as tar:
                for member in tar:
                    if member.isfile():
                        self.fs[user][f"{into}/{member.name}" if into else member.name] = tar.extractfile(member).read()
            if self.corrupt_after_extract:
                self.corrupt_after_extract -= 1
                name = sorted(self.fs[user])[0]
                self.fs[user][name] += b"!"
            return ""
        if command[0] == "sha256sum":
            rows = []
            for path in command[1:]:
                if path in self.remote:
                    data = self.remote[path]
                else:
                    user, name = self._user(path), path.split(f"/{PACKAGE}/", 1)[1]
                    data = self.fs[user].get(name)
                    if data is None:
                        continue
                rows.append(f"{hashlib.sha256(data).hexdigest()}  {path}")
            return "\n".join(rows)
        if command[:2] == ("rm", "-rf"):
            self.calls.append(("shell", text))
            path = command[2]
            if path.startswith("/data/local/tmp/"):
                self.remote = {key: value for key, value in self.remote.items() if not key.startswith(path)}
                self.staged.discard(path)
            else:
                self._remove(path)
            return ""
        if command[0] == "find" and "-print" in command:
            return ""
        if command[0] == "find" and "ls" in command:
            return f"{CONTEXT} {command[1]}"
        if command[0] == "chown" and self.facebook_writes and command[-1].startswith("/data/user/"):
            user = self._user(command[-1])
            self.fs[user].pop("files/GkBootstrap/CLASS_LOADER_INSTALL_JIT_SUSPEND", None)
            self.fs[user]["shared_prefs/lacrima.xml"] = b"<written by facebook/>"
            return ""
        if command[0] in ("chown", "chcon", "find"):
            return ""
        return super().shell(serial, *command, timeout=timeout)

    @staticmethod
    def _rel(path: str) -> str:
        return path.split(f"/{PACKAGE}", 1)[1].lstrip("/")

    def _remove(self, path: str) -> None:
        user, rel = self._user(path), self._rel(path)
        self.fs[user] = {name: data for name, data in self.fs[user].items() if not name.startswith(rel + "/")}

    def _swap(self, script: str) -> str:
        self.calls.append(("swap", script))
        for part in script.split(" && "):
            words = shlex.split(part)
            if words[:2] == ["am", "force-stop"]:
                continue
            if words[:2] == ["rm", "-rf"]:
                for path in words[2:]:
                    self._remove(path)
                if self.fail_swap:
                    self.fail_swap -= 1
                    raise AdbError("mv: rename failed")
            elif words[0] == "mv":
                user, source, target = self._user(words[1]), self._rel(words[1]), self._rel(words[2])
                for name in [name for name in self.fs[user] if name.startswith(source + "/")]:
                    self.fs[user][target + name[len(source):]] = self.fs[user].pop(name)
            else:
                raise AssertionError(f"unexpected swap step: {part}")
        return ""


def run_restore(phone, tmp_path, archive: bytes, user_id=11, **kwargs):
    out = tmp_path / "job"
    out.mkdir(exist_ok=True)
    (out / restore_op.SOURCE_NAME).write_bytes(archive)
    return out, restore_op.restore(phone, USB, user_id, out / restore_op.SOURCE_NAME, out, no_progress, **kwargs)


# --- the worker's restore ----------------------------------------------------------------------------

def test_a_restore_writes_the_backup_saves_the_old_data_and_puts_the_phone_back(tmp_path):
    phone = FilesPhone()
    out, restored = run_restore(phone, tmp_path, hybrid_archive(NEW), expected_user_serial=111)
    assert phone.fs[11] == NEW
    assert restored["files"] == 3 and restored["snapshot"] is True and restored["warnings"] == []
    assert archive_files(out / restore_op.SNAPSHOT_NAME) == OLD  # the previous data, in Hybrid's format
    assert restore_op.read_snapshot(out)["had_data"] is True
    assert restore_op.read_state(out) == {"stage": "verified", "data_changed": True}
    # Back as it was: 10 and 12 running, 12 on screen, 11 stopped again, ADB not root, nothing staged.
    assert phone.running == {10, 12} and phone.current == 12 and not phone.root and not phone.remote
    # The snapshot was taken before anything was removed, with every other user stopped.
    first_rm = next(i for i, call in enumerate(phone.calls) if call[0] == "swap")
    snapshot = next(i for i, call in enumerate(phone.calls) if call[0] == "snapshot")
    assert snapshot < first_rm and ("stop", 10) in phone.calls[:snapshot] and ("stop", 12) in phone.calls[:snapshot]


def test_a_failed_snapshot_registration_blocks_every_device_write(tmp_path):
    phone = FilesPhone()

    def refuse_snapshot():
        assert phone.fs[11] == OLD
        raise restore_op.RestoreFailed("The backup library could not save the snapshot.")

    with pytest.raises(restore_op.RestoreFailed, match="could not save the snapshot"):
        run_restore(phone, tmp_path, hybrid_archive(NEW), expected_user_serial=111, save_snapshot=refuse_snapshot)
    assert phone.fs[11] == OLD and not phone.root and not phone.remote
    assert not any(call[0] == "swap" for call in phone.calls)


def test_an_unsafe_backup_is_refused_before_the_phone_is_touched(tmp_path):
    for bad in (hybrid_archive({"../escape": b"x"}), hybrid_archive({}, extra=["data/data/other.app/databases/x"]),
                hybrid_archive({"lib/evil.so": b"x"}), b"not a gzip file", hybrid_archive({})):
        phone = FilesPhone()
        with pytest.raises(restore_op.RestoreFailed):
            run_restore(phone, tmp_path, bad)
        assert not any(call[0] in ("root", "stop", "switch") for call in phone.calls)
        assert phone.fs[11] == OLD


def test_a_bad_copy_fails_before_the_users_data_is_touched(tmp_path):
    phone = FilesPhone()
    phone.corrupt_after_extract = 1  # the staged copy is wrong
    with pytest.raises(restore_op.RestoreFailed, match="did not match the backup"):
        run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == OLD and not any(call[0] == "swap" for call in phone.calls)
    assert restore_op.read_state(tmp_path / "job") == {"stage": "failed-before-change", "data_changed": False}
    assert phone.running == {10, 12} and not phone.root


def test_facebook_writing_its_files_during_the_restore_does_not_fail_it(tmp_path):
    phone = FilesPhone(files={**OLD, "files/GkBootstrap/CLASS_LOADER_INSTALL_JIT_SUSPEND": b"1"})
    phone.facebook_writes = True  # something on the phone starts Facebook while the backup is staged
    _, restored = run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == NEW and restored["files"] == 3
    swap = next(call[1] for call in phone.calls if call[0] == "swap")
    assert swap.startswith(f"am force-stop --user 11 {PACKAGE} && rm -rf ")


def test_a_failed_swap_is_rolled_back_to_the_previous_data(tmp_path):
    phone = FilesPhone()
    phone.fail_swap = 1
    with pytest.raises(restore_op.RestoreFailed, match="previous data was put back") as caught:
        run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert not isinstance(caught.value, restore_op.RollbackFailed)
    assert phone.fs[11] == OLD
    assert restore_op.read_state(tmp_path / "job") == {"stage": "rolled-back", "data_changed": False}
    assert phone.running == {10, 12} and not phone.root


def test_a_failed_rollback_says_so_and_keeps_the_snapshot(tmp_path):
    phone = FilesPhone()
    phone.fail_swap = 2  # the restore's swap and the rollback's both fail
    with pytest.raises(restore_op.RollbackFailed, match="Keep Facebook closed"):
        run_restore(phone, tmp_path, hybrid_archive(NEW))
    out = tmp_path / "job"
    assert restore_op.read_state(out)["stage"] == "rollback-failed"
    assert archive_files(out / restore_op.SNAPSHOT_NAME) == OLD


def test_a_failure_before_any_change_leaves_the_data_alone(tmp_path, monkeypatch):
    phone = FilesPhone()
    monkeypatch.setattr(phone, "push", lambda *args, **kwargs: (_ for _ in ()).throw(AdbError("push failed")))
    with pytest.raises(AdbError):
        run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == OLD
    assert restore_op.read_state(tmp_path / "job") == {"stage": "failed-before-change", "data_changed": False}
    assert not any(call[0] == "extract" for call in phone.calls)


def test_a_user_without_facebook_data_gets_the_backup_and_no_snapshot(tmp_path):
    phone = FilesPhone(files={})
    out, restored = run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == NEW and restored["snapshot"] is False
    assert restore_op.read_snapshot(out) == {"had_data": False, "user_id": 11, "user_serial": 111, "sha256": None, "size": 0}


def test_a_cleaned_user_with_empty_data_folders_restores_without_a_snapshot(tmp_path):
    # A freshly cleaned (or reinstalled) user: Facebook's top folders exist but hold no file. The
    # snapshot must treat that as "no data to save" instead of failing with "The backup has no app files".
    phone = FilesPhone(files={})
    phone.empty_tops[11] = {"databases", "files"}
    out, restored = run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == NEW and restored["snapshot"] is False
    assert restore_op.read_snapshot(out) == {"had_data": False, "user_id": 11, "user_serial": 111, "sha256": None, "size": 0}
    assert restore_op.read_state(out) == {"stage": "verified", "data_changed": True}


def test_rolling_back_a_user_that_had_no_data_empties_it_again(tmp_path):
    phone = FilesPhone(files={})
    phone.fail_swap = 1
    with pytest.raises(restore_op.RestoreFailed, match="put back"):
        run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == {}


def test_a_recreated_user_or_a_phone_without_facebook_is_refused(tmp_path):
    with pytest.raises(restore_op.RestoreFailed, match="created again"):
        run_restore(FilesPhone(), tmp_path, hybrid_archive(NEW), expected_user_serial=999)
    phone = FilesPhone()
    phone.installed, phone.facebook_on_phone = {10, 12}, False
    with pytest.raises(restore_op.RestoreFailed, match="not on this phone at all"):
        run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert not any(call[0] == "install_existing" for call in phone.calls)
    with pytest.raises(restore_op.RestoreFailed, match="main user"):
        run_restore(FilesPhone(), tmp_path, hybrid_archive(NEW), user_id=0)


def test_no_user_is_started_again_while_adb_stays_root(tmp_path):
    phone = FilesPhone()
    phone.root = True  # already root before the restore: left as found
    _, restored = run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == NEW
    assert phone.running == set() and any("left stopped" in warning for warning in restored["warnings"])


def test_the_worker_reports_failures_with_whether_data_changed(tmp_path):
    phone = FilesPhone()
    phone.fail_swap = 2
    out = tmp_path / "job"
    out.mkdir()
    (out / restore_op.SOURCE_NAME).write_bytes(hybrid_archive(NEW))
    assert restore_op.run_worker(["--serial", USB, "--user", "11", "--out", str(out)], client=phone) == 1
    result = restore_op.read_result(out)
    assert result["status"] == "failed" and result["rollback_failed"] is True and result["data_changed"] is True


# --- the job around it -------------------------------------------------------------------------------

def account_config(profile_id, user_id, name):
    return {"id": profile_id, "name": name, "runtime": {"kind": android_devices.ANDROID_RUNTIME, "device_serial": USB,
                                                       "android_user_id": user_id, "android_user_serial": 100 + user_id}}


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    android_devices.DEVICES_FILE.write_text(json.dumps({"devices": {USB: {
        "serial": USB, "aliases": [USB], "label": "Pixel",
        "last_scan": {"users": [{"user_id": 10, "name": "u10", "user_serial": 110},
                                {"user_id": 11, "name": "u11", "user_serial": 111}]}}}}))
    monkeypatch.setattr(android_devices, "_switch_locks", {})
    monkeypatch.setattr(android_devices, "PROFILES_DIR", tmp_path / "profiles")
    for profile_id, user_id, name in (("acct11", 11, "Alice"),):
        folder = tmp_path / "profiles" / profile_id
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps({**account_config(profile_id, user_id, name),
                                                        "account": {"facebook_uid": ALICE_UID}}))
    monkeypatch.setattr(android_ownership, "ensure_primary", lambda serial, client=None: None)
    monkeypatch.setattr(hybrid_library, "hybrid_running", lambda: None)
    maintenance_jobs.reset_for_tests(tmp_path / "maintenance_jobs.json")
    library.reset_for_tests(tmp_path / "pm_backups")
    yield FilesPhone()


# Alice's own data: the backup holds her UID, and the fixture's account "Alice" is that identity.
ALICE_UID = "61500000009"
ALICE_FILES = {**NEW, "shared_prefs/authentication.xml": f'<map><string name="uid">{ALICE_UID}</string></map>'.encode()}


def own_backup(tmp_path, files, profile_id=None, profile_name=None, job_id="capture-1"):
    archive = tmp_path / f"{job_id}.tar.gz"
    archive.write_bytes(hybrid_archive(files))
    return library.register(job_id, archive, {"phone": USB, "user_id": 11, "profile_id": profile_id,
                                              "profile_name": profile_name})


def restore_worker(*, result=None, snapshot: bytes | None = None, state=None, die=False, wait_for_snapshot=False):
    """A stand-in restore worker: writes a snapshot, its state and (unless it dies) a result."""
    return f"""
import hashlib, json, os, sys
from pathlib import Path
out = Path(sys.argv[1])
snapshot = {snapshot!r}
if snapshot is not None:
    (out / "snapshot.tar.gz").write_bytes(snapshot)
    (out / "snapshot.json").write_text(json.dumps({{"had_data": True, "user_id": 11, "user_serial": 111,
        "sha256": hashlib.sha256(snapshot).hexdigest(), "size": len(snapshot)}}))
if {wait_for_snapshot!r}:
    print(json.dumps({{"event": "snapshot-ready"}}), flush=True)
    assert sys.stdin.readline() == "snapshot-saved\\n"
    with __import__("sqlite3").connect(out.parent.parent / "library.sqlite3") as db:
        backup_id, = db.execute("SELECT id FROM backups WHERE job_id = ?", (out.name,)).fetchone()
    assert (out.parent.parent / (backup_id + ".tar.gz")).read_bytes() == snapshot
    assert (out / "snapshot.tar.gz").read_bytes() == snapshot
(out / "state.json").write_text(json.dumps({state or {"stage": "verified", "data_changed": True}!r}))
if {die!r}:
    os._exit(9)
(out / "result.json").write_text(json.dumps({result!r}))
"""


SNAPSHOT = hybrid_archive(OLD)
RESTORED = {"status": "succeeded", "restored": {"user_id": 11, "user_serial": 111, "files": 3, "warnings": []}}


def config_of(tmp_path, profile_id):
    return json.loads((tmp_path / "profiles" / profile_id / "config.json").read_text())


def test_restoring_another_identity_needs_confirmation_then_removes_the_account(phone, tmp_path, monkeypatch):
    held = proxy_pool(tmp_path, monkeypatch, {"p1": ["acct11"]})
    backup = own_backup(tmp_path, NEW, profile_id="someone-else", profile_name="Bob")
    preview = jobs.restore_preview(USB, 11, "phone_manager", backup["id"])
    assert preview["detaches_account"] and not preview["same_identity"] and preview["account"]["name"] == "Alice"
    with pytest.raises(jobs.AdmissionRefused, match="Confirm"):
        jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)
    assert android_devices.job_on(USB) is None and maintenance_jobs.jobs() == []

    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED, snapshot=SNAPSHOT)))
    job = jobs.start_restore(USB, 11, "phone_manager", backup["id"], replace_account=True, client=phone)
    assert android_devices.job_on(USB) == f"maintenance:restore:{job['id']}"
    done = wait_finished(job["id"])
    assert done["state"] == "succeeded" and done["result"]["detached_profile_id"] == "acct11"
    # The old account is removed and its proxy freed: it lives on only as the "Before restore" backup.
    assert done["result"]["removed_profile"] is True
    assert not (tmp_path / "profiles" / "acct11").exists() and jobs.linked_account(USB, 11, 111) is None
    assert held() == {"p1": []}
    # The previous data is a "Before restore" backup, and the phone is free.
    before = [item for item in library.listing() if item["kind"] == library.KIND_BEFORE_RESTORE]
    assert len(before) == 1 and before[0]["id"] == done["result"]["snapshot_backup_id"]
    assert archive_files(library.archive_path(before[0])) == OLD
    assert android_devices.job_on(USB) is None
    assert library.restores_for_phone(USB)[0]["detached_profile_id"] == "acct11"


BOB_UID = "61500000002"
BOB_FILES = {**NEW, "shared_prefs/authentication.xml": f'<map><string name="uid">{BOB_UID}</string></map>'.encode(),
             f"shared_prefs/logged_in_{BOB_UID}.xml": b'<map><string name="name">Bob Chan</string></map>'}


def proxy_pool(tmp_path, monkeypatch, holders):
    from backend.services import proxy_service
    pool = tmp_path / "proxy_pool.json"
    pool.write_text(json.dumps([{"id": proxy_id, "host": f"10.0.0.{index}", "port": 1080, "type": "socks5",
                                 "profile_ids": ids, "profile_id": ids[0] if ids else None, "assigned": bool(ids)}
                                for index, (proxy_id, ids) in enumerate(holders.items(), 1)]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)
    return lambda: {entry["id"]: proxy_service.holders(entry) for entry in json.loads(pool.read_text())}


def test_restoring_another_identity_can_make_its_account_on_the_same_user(phone, tmp_path, monkeypatch):
    held = proxy_pool(tmp_path, monkeypatch, {"p1": ["acct11"], "p2": []})
    backup = own_backup(tmp_path, BOB_FILES)
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED, snapshot=SNAPSHOT)))
    job = jobs.start_restore(USB, 11, "phone_manager", backup["id"], replace_account=True,
                             new_account={"name": "", "proxy": "keep"}, client=phone)
    done = wait_finished(job["id"])
    assert done["state"] == "succeeded" and done["result"]["detached_profile_id"] == "acct11"
    new_id = done["result"]["created_profile_id"]
    assert new_id and done["result"]["created_profile_name"] == "Bob Chan" and done["result"]["create_error"] is None
    # The new account is Bob, on the same user, with the proxy the old account had.
    assert jobs.linked_account(USB, 11, 111)["profile_id"] == new_id
    config = config_of(tmp_path, new_id)
    assert config["account"]["facebook_uid"] == BOB_UID and config["network"]["proxy_id"] == "p1"
    assert held() == {"p1": [new_id], "p2": []}
    assert done["result"]["removed_profile"] is True and not (tmp_path / "profiles" / "acct11").exists()


def test_a_new_account_after_a_restore_takes_a_fresh_proxy_and_the_name_given(phone, tmp_path, monkeypatch):
    held = proxy_pool(tmp_path, monkeypatch, {"p1": ["acct11"], "p2": []})
    backup = own_backup(tmp_path, BOB_FILES)
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED, snapshot=SNAPSHOT)))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], replace_account=True,
                                            new_account={"name": "Shop 2", "proxy": "fresh"}, client=phone)["id"])
    new_id = done["result"]["created_profile_id"]
    assert config_of(tmp_path, new_id)["name"] == "Shop 2"
    assert held() == {"p1": [], "p2": [new_id]}  # the replaced account is removed, freeing p1


def test_no_account_is_made_for_an_identity_that_already_is_an_account(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES)
    restored = {**RESTORED["restored"], "user_id": 10, "user_serial": 110}
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result={**RESTORED, "restored": restored})))
    # Alice is acct11 on user 11 of this very phone, so the phone refuses her a second time first.
    with pytest.raises(jobs.AdmissionRefused, match="already on u11"):
        jobs.start_restore(USB, 10, "phone_manager", backup["id"], new_account={"name": ""}, client=phone)
    with pytest.raises(jobs.AdmissionRefused, match="no replaced account"):
        jobs.start_restore(USB, 10, "phone_manager", own_backup(tmp_path, BOB_FILES, job_id="c2")["id"],
                           new_account={"proxy": "keep"}, client=phone)
    assert maintenance_jobs.jobs() == []


def test_an_identity_already_on_another_user_of_the_phone_is_refused(phone, tmp_path, monkeypatch):
    from backend.modules.phone_manager import restore_many
    # The phone showed Bob on user 10; restoring Bob into user 11 would put him on the phone twice.
    library.observe(USB, 10, 110, BOB_UID, "Bob Chan", library.READ)
    backup = own_backup(tmp_path, BOB_FILES)
    preview = jobs.restore_preview(USB, 11, "phone_manager", backup["id"])
    assert preview["on_other_user"] == {"user_id": 10, "user_name": "u10"} and "already on u10" in preview["duplicate_refusal"]
    with pytest.raises(jobs.AdmissionRefused, match="already on u10"):
        jobs.start_restore(USB, 11, "phone_manager", backup["id"], replace_account=True, client=phone)
    with pytest.raises(jobs.AdmissionRefused, match="already on u10"):
        restore_many.start(USB, [{"backup_id": backup["id"], "user_id": 11, "user_serial": 111, "replace_account": True}])
    assert maintenance_jobs.jobs() == []
    # Into the user that holds him, it is a plain restore; and a run that overwrites user 10 frees him.
    assert jobs.restore_preview(USB, 10, "phone_manager", backup["id"])["on_other_user"] is None
    assert jobs.holder_on_phone(USB, BOB_UID, 11, skip=frozenset({10})) is None


def test_the_same_identity_twice_in_one_run_is_refused(phone, tmp_path):
    from backend.modules.phone_manager import restore_many
    first = own_backup(tmp_path, BOB_FILES, job_id="c1")
    second = own_backup(tmp_path, {**BOB_FILES, "databases/other": b"x"}, job_id="c2")
    with pytest.raises(jobs.AdmissionRefused, match="same Facebook account"):
        restore_many.start(USB, [{"backup_id": first["id"], "user_id": 10, "user_serial": 110},
                                 {"backup_id": second["id"], "user_id": 11, "user_serial": 111}])


def test_a_linked_account_counts_as_holding_its_identity(phone, tmp_path):
    # acct11 on user 11 is Alice, with no observation recorded: Alice still can't go onto user 10.
    backup = own_backup(tmp_path, ALICE_FILES)
    with pytest.raises(jobs.AdmissionRefused, match="already on u11"):
        jobs.start_restore(USB, 10, "phone_manager", backup["id"], client=phone)


def test_restoring_the_accounts_own_backup_keeps_it_linked(phone, tmp_path, monkeypatch):
    # The same identity: the backup holds UID 61500000001 and the account is that identity.
    auth = {"shared_prefs/authentication.xml": b'<map><string name="uid">61500000001</string></map>'}
    backup = own_backup(tmp_path, {**NEW, **auth}, profile_id="acct11", profile_name="Alice")
    config = config_of(tmp_path, "acct11")
    config["account"] = {"facebook_uid": "61500000001"}
    (tmp_path / "profiles" / "acct11" / "config.json").write_text(json.dumps(config))
    assert jobs.restore_preview(USB, 11, "phone_manager", backup["id"])["same_identity"]
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED, snapshot=SNAPSHOT)))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "succeeded" and done["result"]["detached_profile_id"] is None
    assert config_of(tmp_path, "acct11")["runtime"]["android_user_id"] == 11
    assert account_hold.on_hold(config_of(tmp_path, "acct11")) is None


def test_a_user_without_an_account_needs_no_confirmation(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, NEW)
    restored = {**RESTORED["restored"], "user_id": 10, "user_serial": 110}
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result={**RESTORED, "restored": restored})))
    done = wait_finished(jobs.start_restore(USB, 10, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "succeeded" and done["result"]["snapshot_backup_id"] is None


def test_restore_worker_is_authorized_only_after_snapshot_is_registered(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES)
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(
        result=RESTORED, snapshot=SNAPSHOT, wait_for_snapshot=True)))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "succeeded"
    snapshot = library.get(done["result"]["snapshot_backup_id"])
    assert snapshot["kind"] == library.KIND_BEFORE_RESTORE
    assert archive_files(library.archive_path(snapshot)) == OLD


def test_an_interrupted_restore_files_the_snapshot_and_keeps_the_phone(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES, profile_id="acct11")
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(
        snapshot=SNAPSHOT, state={"stage": "restoring", "data_changed": True}, die=True)))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "interrupted" and "part-written" in done["error"]
    assert done["result"]["snapshot_backup_id"]
    assert phone_reservations.holder(USB)["state"] == phone_reservations.INTERRUPTED
    assert not android_devices.hold_for_job(USB, "post:e1")
    assert config_of(tmp_path, "acct11")["runtime"]["android_user_id"] == 11  # nothing detached


def test_a_failed_rollback_keeps_the_phone_held_and_a_rolled_back_one_frees_it(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES, profile_id="acct11")
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(snapshot=SNAPSHOT, result={
        "status": "failed", "error": "both failed", "rollback_failed": True, "data_changed": True})))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "failed" and phone_reservations.holder(USB)["state"] == phone_reservations.INTERRUPTED
    phone_reservations.clear_interrupted(USB)

    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(snapshot=SNAPSHOT, result={
        "status": "failed", "error": "put back", "rollback_failed": False, "data_changed": False})))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "failed" and android_devices.job_on(USB) is None
    assert config_of(tmp_path, "acct11")["runtime"]["android_user_id"] == 11


def test_a_backup_whose_file_changed_is_refused_and_frees_the_phone(phone, tmp_path):
    backup = own_backup(tmp_path, NEW)
    library.archive_path(backup).write_bytes(b"tampered")
    with pytest.raises(jobs.AdmissionRefused, match="checksum"):
        jobs.start_restore(USB, 10, "phone_manager", backup["id"], client=phone)
    assert android_devices.job_on(USB) is None
    assert maintenance_jobs.jobs()[0]["state"] == "failed"


def test_nothing_starts_while_hybrid_is_running(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, NEW)
    monkeypatch.setattr(hybrid_library, "hybrid_running", lambda: 4242)
    with pytest.raises(jobs.AdmissionRefused, match="Hybrid Phone Manager is running"):
        jobs.start_restore(USB, 10, "phone_manager", backup["id"], client=phone)
    with pytest.raises(jobs.AdmissionRefused, match="Hybrid Phone Manager is running"):
        jobs.start_capture(USB, 10, client=phone)
    assert android_devices.job_on(USB) is None


def test_a_hybrid_backup_is_copied_read_only_and_counts_as_another_identity(phone, tmp_path, monkeypatch):
    data = tmp_path / "hybrid"
    folder = data / ".runtime" / "backup-library"
    folder.mkdir(parents=True)
    archive = hybrid_archive(NEW)
    (folder / "b1.gz").write_bytes(archive)
    db = sqlite3.connect(folder / "library.sqlite3")
    db.executescript("""CREATE TABLE accounts (uid TEXT PRIMARY KEY, name TEXT, password TEXT, secret TEXT);
                        CREATE TABLE backups (id TEXT PRIMARY KEY, sha256 TEXT, filename TEXT, size INTEGER,
                                              collection TEXT, uploaded REAL, account_uid TEXT);""")
    db.execute("INSERT INTO accounts VALUES ('6150', 'Carol', 'pw', '')")
    db.execute("INSERT INTO backups VALUES ('b1', ?, 'carol.tar.gz', ?, 'c', 0, '6150')",
               (hashlib.sha256(archive).hexdigest(), len(archive)))
    db.commit()
    db.close()
    before = hashlib.sha256((folder / "library.sqlite3").read_bytes()).hexdigest()
    monkeypatch.setattr(hybrid_library, "data_dir", lambda: data)

    preview = jobs.restore_preview(USB, 11, "hybrid", "b1")
    assert preview["backup"]["account_name"] == "Carol" and preview["detaches_account"]
    assert "password" not in json.dumps(preview)
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED)))
    job = jobs.start_restore(USB, 11, "hybrid", "b1", replace_account=True, client=phone)
    wait_finished(job["id"])
    assert (folder / "b1.gz").read_bytes() == archive
    assert hashlib.sha256((folder / "library.sqlite3").read_bytes()).hexdigest() == before
    assert library.restores_for_phone(USB)[0]["account_name"] == "Carol"


def test_the_restore_routes(phone, tmp_path, monkeypatch):
    app = FastAPI()
    module_registry.include_modules(app)
    client = TestClient(app)
    backup = own_backup(tmp_path, NEW, profile_id="other")
    url = f"/api/phone-manager/phones/{USB}/users/11"
    preview = client.get(f"{url}/restore-preview", params={"source": "phone_manager", "backup_id": backup["id"]})
    assert preview.status_code == 200 and preview.json()["detaches_account"]
    assert client.get(f"{url}/restore-preview", params={"source": "phone_manager", "backup_id": "nope"}).status_code == 404
    monkeypatch.setattr(jobs, "AdbClient", lambda: phone)
    body = {"source": "phone_manager", "backup_id": backup["id"], "user_serial": preview.json()["user_serial"]}
    stale = client.post(f"{url}/restore", json={**body, "user_serial": 999, "replace_account": True})
    assert stale.status_code == 400 and "changed after the preview" in stale.json()["detail"]
    refused = client.post(f"{url}/restore", json=body)
    assert refused.status_code == 400 and "Confirm" in refused.json()["detail"]
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED)))
    started = client.post(f"{url}/restore", json={**body, "replace_account": True})
    assert started.status_code == 200 and started.json()["operation"] == "restore"
    wait_finished(started.json()["id"])
    users = client.get(f"/api/phone-manager/phones/{USB}/identities").json()["users"]
    user11 = next(user for user in users if user["user_id"] == 11)
    assert user11["identity"]["source"] == "pm_restored" and user11["account"] is None


def test_a_detached_account_cannot_be_opened_or_cleaned(phone, tmp_path, monkeypatch):
    from backend.services import android_clean, android_network
    monkeypatch.setattr(android_network, "PROFILES_DIR", tmp_path / "profiles")
    assert android_devices.detach_from_user("acct11", "restored over")
    with pytest.raises(ValueError, match="restored over"):
        android_network._account("acct11")
    with pytest.raises(ValueError, match="restored over"):
        android_clean._account("acct11")
    assert not android_devices.detach_from_user("acct11", "again")  # already unlinked


def test_after_a_restart_a_finished_restore_is_settled(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES, profile_id="acct11")
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(result=RESTORED, snapshot=SNAPSHOT)))
    monkeypatch.setattr(jobs, "_watch_process", lambda job_id, proc: proc.wait())
    job = jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)
    deadline = time.monotonic() + 10
    while phone_reservations.process_alive(maintenance_jobs.get(job["id"])["worker_pid"],
                                           maintenance_jobs.get(job["id"])["worker_started"]):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    monkeypatch.setattr(phone_reservations, "RUN_ID", "next-run")
    phone_reservations.reconcile()
    assert jobs.reconcile() == []
    assert maintenance_jobs.get(job["id"])["state"] == "succeeded" and android_devices.job_on(USB) is None


def test_a_user_without_facebook_or_setup_is_readied_then_restored(tmp_path):
    phone = FilesPhone(files={})
    phone.installed.discard(11)
    phone.setup_done.discard(11)
    _, restored = run_restore(phone, tmp_path, hybrid_archive(NEW))
    assert phone.fs[11] == NEW
    assert ("install_existing", 11) in phone.calls
    assert ("put_setting", "user_setup_complete", "1", 11) in phone.calls
    # Set up and installed before anything is written.
    first_write = next(index for index, call in enumerate(phone.calls) if call[0] == "push")
    assert phone.calls.index(("install_existing", 11)) < first_write


# --- the Library: a backup found unusable is marked broken --------------------------------------------

def test_a_backup_whose_file_changed_is_marked_broken(phone, tmp_path):
    backup = own_backup(tmp_path, NEW)
    library.archive_path(backup).write_bytes(b"tampered")
    with pytest.raises(jobs.AdmissionRefused):
        jobs.start_restore(USB, 10, "phone_manager", backup["id"], client=phone)
    assert library.get(backup["id"])["broken"] is not None


def test_only_an_invalid_archive_marks_the_backup_broken_not_a_phone_failure(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES, profile_id="acct11")
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(snapshot=SNAPSHOT, result={
        "status": "failed", "error": "Unlock this user", "rollback_failed": False, "data_changed": False})))
    wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert library.get(backup["id"])["broken"] is None

    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(snapshot=SNAPSHOT, result={
        "status": "failed", "error": "The backup has no app files.", "rollback_failed": False,
        "archive_invalid": True, "data_changed": False})))
    wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert library.get(backup["id"])["broken"] is not None


def test_the_worker_says_when_the_archive_itself_is_invalid(tmp_path):
    out = tmp_path / "job"
    out.mkdir()
    (out / restore_op.SOURCE_NAME).write_bytes(b"not a gzip file")
    phone = FilesPhone()
    assert restore_op.run_worker(["--serial", USB, "--user", "11", "--out", str(out)], client=phone) == 1
    result = restore_op.read_result(out)
    assert result["archive_invalid"] is True and result["data_changed"] is False
    assert phone.fs[11] == OLD


# A user with Facebook installed but nobody logged in: what a cleared or logged-out user leaves.
EMPTY_SNAPSHOT = hybrid_archive({"shared_prefs/lacrima.xml": b"<map/>"})


def test_a_worked_restore_drops_a_before_restore_backup_with_no_login(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES)
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(
        result=RESTORED, snapshot=EMPTY_SNAPSHOT, wait_for_snapshot=True)))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "succeeded" and done["result"]["snapshot_backup_id"] is None
    assert not [item for item in library.listing() if item["kind"] == library.KIND_BEFORE_RESTORE]
    assert library.restores_for_phone(USB)[0]["snapshot_backup_id"] is None


def test_an_interrupted_restore_keeps_even_an_empty_before_restore_backup(phone, tmp_path, monkeypatch):
    backup = own_backup(tmp_path, ALICE_FILES, profile_id="acct11")
    monkeypatch.setattr(jobs, "_spawn", fake_worker(restore_worker(
        snapshot=EMPTY_SNAPSHOT, state={"stage": "restoring", "data_changed": True}, die=True)))
    done = wait_finished(jobs.start_restore(USB, 11, "phone_manager", backup["id"], client=phone)["id"])
    assert done["state"] == "interrupted"
    kept = library.get(done["result"]["snapshot_backup_id"])
    assert kept["kind"] == library.KIND_BEFORE_RESTORE


def test_an_unreadable_archive_never_counts_as_holding_no_login(tmp_path):
    broken = tmp_path / "broken.tar.gz"
    broken.write_bytes(b"not a gzip file")
    assert identities.archive_has_login(broken)
    empty = tmp_path / "empty.tar.gz"
    empty.write_bytes(EMPTY_SNAPSHOT)
    assert not identities.archive_has_login(empty)
