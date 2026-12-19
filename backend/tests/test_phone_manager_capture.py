"""Phase 3 of the mini app plan: backup capture as a durable maintenance job.

A fake phone stands in for ADB; it keeps users, the user on screen, ADB root and staging files, so
the tests can check the phone is left on the owner with every other user stopped, whatever happens."""
import hashlib
import io
import json
import re
import shlex
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import jobs, library
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)
from backend.modules.phone_manager.operations import capture as capture_op
from backend.services import android_devices, android_ownership
from backend.services.adb_client import AdbError, AndroidUser
from backend.services.web_gateway import GATEWAY_HEADER

USB = "R58M12345ABC"
PACKAGE = capture_op.PACKAGE


def facebook_tar() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in (("databases/prefs_db", b"db"), ("shared_prefs/a.xml", b"<map/>")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakePhone:
    def __init__(self, *, rootable=True, current=12, running=(10, 12), corrupt_copy=False, connection="usb",
                 su=None, su_granted=True):
        self.root = False
        # A stock phone rooted with Magisk: `adb root` refused, root through this su instead.
        self.su, self.su_granted = su, su_granted
        self.given_to_shell: set[str] = set()
        self.rootable = rootable
        self.current = current
        self.running = set(running)
        self.users_ = [0, 10, 11, 12]
        self.staged: set[str] = set()
        self.corrupt_copy = corrupt_copy
        self.connection = connection
        self.calls: list[tuple] = []
        self.tar = facebook_tar()
        self.fail_copies = 0  # the next N copies fail: Facebook deleted a file while tar read it

    # AdbClient surface used by the capture and the admission checks
    def root_available(self, serial):
        return self.root or self.rootable or bool(self.su)

    def adb_root_possible(self, serial):
        return self.root or self.rootable

    def su_path(self, serial):
        return self.su

    def devices(self):
        return [{"serial": USB, "aliases": [USB], "state": "device", "connection": self.connection}]

    def users(self, serial):
        return [AndroidUser(uid, f"u{uid}", 0x10, uid == 0 or uid in self.running) for uid in self.users_]

    def user_serials(self, serial):
        return {uid: 100 + uid for uid in self.users_}

    def current_user(self, serial):
        return self.current

    def package_installed(self, serial, user_id, package):
        return user_id != 0

    def set_adb_root(self, serial, enabled):
        self.calls.append(("root", enabled))
        if enabled and not self.rootable:
            raise AdbError("adbd cannot run as root in production builds")
        self.root = enabled

    def switch_user(self, serial, user_id):
        self.calls.append(("switch", user_id))
        self.current = user_id
        if user_id:
            self.running.add(user_id)

    def stop_user(self, serial, user_id):
        self.calls.append(("stop", user_id))
        if user_id == self.current:
            raise AdbError("Can't stop current user")
        self.running.discard(user_id)

    def start_user(self, serial, user_id):
        self.calls.append(("start", user_id))
        self.running.add(user_id)

    def pull(self, serial, remote, local, timeout=180):
        # ADB pulls as root only when ADB itself is root; through su it is the shell user.
        assert remote in {f"{path}/app.tar" for path in self.staged}
        assert self.root or remote.rsplit("/", 1)[0] in self.given_to_shell
        Path(local).write_bytes(self.tar)

    def shell(self, serial, *command, timeout=None):
        command = as_the_phone_parses(command)
        if self.su and command[:2] == (self.su, "-c"):
            if not self.su_granted:
                return "Permission denied"
            self.calls.append(("su", command[2]))
            was, self.root = self.root, True
            try:
                return self.shell(serial, command[2], timeout=timeout)
            finally:
                self.root = was
        text = " ".join(command)
        self.calls.append(("shell", text))
        if command[0] == "chown" and self.root:
            self.given_to_shell.add(command[-1])
        if command[0] == "id":
            return "uid=0(root) gid=0(root)" if self.root else "uid=2000(shell)"
        if command[:3] == ("dumpsys", "activity", "users"):
            return "\n".join(f"User #{uid}: state=RUNNING_UNLOCKED" for uid in sorted(self.running))
        if command[0] == "du":
            return "2048\t/data/user/12"
        if command[0] == "df":
            return "Filesystem 1K-blocks Used Available Use% Mounted\n/dev/block 100000000 1 90000000 1% /data"
        if command[0] == "mkdir":
            self.staged.add(command[-1])
            return ""
        if command[0] == "sh":  # only the script after -c runs
            script = command[2] if len(command) > 2 else ""
            if "test -d " in script:
                return "yes" if "/databases" in script or "/shared_prefs" in script else ""
            return run_script(self, serial, script)
        if command[:2] == ("tar", "-cf") and self.fail_copies:
            self.fail_copies -= 1
            raise AdbError("tar: databases/x-journal: No such file or directory")
        if command[0] == "sha256sum":
            digest = hashlib.sha256(self.tar).hexdigest()
            return ("0" * 64 if self.corrupt_copy else digest) + "  /data/local/tmp/x/app.tar"
        if command[:2] == ("rm", "-rf"):
            self.staged.discard(command[2])
            return ""
        return ""


def as_the_phone_parses(command):
    """What a phone's shell runs: `adb shell` joins its arguments with spaces and the phone's shell
    splits that line again, so `sh -c` gets only the next word unless the script is quoted."""
    line = " ".join(command)
    if re.search(r"(^|\s)[()](\s|$)", line):
        raise AssertionError(f"An unquoted bracket is a syntax error in the phone's shell: {line}")
    return tuple(shlex.split(line))


def run_script(phone, serial, script: str) -> str:
    """Runs a `sh -c` script's commands one by one; `; true` and `2>/dev/null` hide a failure."""
    out = []
    for part in re.split(r" && |; ", script):
        if part.strip() == "true":
            continue
        try:
            out.append(phone.shell(serial, part.replace(" 2>/dev/null", "")))
        except AdbError:
            if " 2>/dev/null" not in part or "; true" not in script:
                raise
    return "\n".join(out)


def no_progress(stage, message):
    pass


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    android_devices.DEVICES_FILE.write_text(json.dumps({"devices": {USB: {
        "serial": USB, "aliases": [USB], "label": "Pixel",
        "last_scan": {"users": [{"user_id": 10, "name": "u10", "user_serial": 110},
                                {"user_id": 11, "name": "u11", "user_serial": 111}]}}}}))
    monkeypatch.setattr(android_devices, "_switch_locks", {})
    monkeypatch.setattr(android_devices, "linked_profiles", lambda root=None: [])
    monkeypatch.setattr(android_ownership, "ensure_primary", lambda serial, client=None: None)
    monkeypatch.setattr(jobs.hybrid_library, "hybrid_running", lambda: None)
    maintenance_jobs.reset_for_tests(tmp_path / "maintenance_jobs.json")
    library.reset_for_tests(tmp_path / "pm_backups")
    yield FakePhone()


# --- the capture itself -----------------------------------------------------------------------------

def test_a_capture_saves_hybrids_format_and_puts_the_phone_back(phone, tmp_path):
    origin = capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    with tarfile.open(tmp_path / capture_op.ARCHIVE_NAME) as archive:
        names = sorted(member.name for member in archive)
    assert names == [f"data/data/{PACKAGE}/databases/prefs_db", f"data/data/{PACKAGE}/shared_prefs/a.xml"]
    assert origin["user_id"] == 11 and origin["user_serial"] == 111 and origin["warnings"] == []
    # Left on the owner with every other user stopped (10 and 12 are not started again), ADB not
    # root, nothing left in /data/local/tmp.
    assert phone.running == set() and phone.current == 0
    assert not phone.root and not phone.staged
    # Everything else was stopped before Facebook was copied.
    first_copy = next(i for i, call in enumerate(phone.calls) if call[0] == "shell" and call[1].startswith("tar "))
    assert ("stop", 10) in phone.calls[:first_copy] and ("stop", 12) in phone.calls[:first_copy]


def test_only_the_copied_folders_count_towards_the_size_limit(tmp_path):
    """Caches and downloaded code (lib-compressed, JS bundles) can be hundreds of MiB; they are not
    backed up, so they must not make the backup fail."""
    phone = FakePhone()
    capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    sizes = [call[1] for call in phone.calls if call[0] == "shell" and call[1].startswith("du ")]
    assert sizes == [f"du -sk /data/user/11/{PACKAGE}/databases /data/user/11/{PACKAGE}/shared_prefs"]
    size_script = next(call[1] for call in phone.calls if call[0] == "shell" and call[1].startswith("sh -c du "))
    assert size_script.endswith("2>/dev/null; true")  # a file Facebook deletes meanwhile does not fail it


def test_facebook_deleting_a_file_during_the_copy_is_retried_with_facebook_stopped_again(tmp_path):
    phone = FakePhone()
    phone.fail_copies = capture_op.COPY_TRIES - 1
    capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert (tmp_path / capture_op.ARCHIVE_NAME).exists()
    copies = [call[1] for call in phone.calls if call[0] == "shell" and call[1].startswith("sh -c am force-stop")]
    assert len(copies) == capture_op.COPY_TRIES and all(" && tar -cf " in copy for copy in copies)


def test_a_copy_that_keeps_failing_stops_the_capture(tmp_path):
    phone = FakePhone()
    phone.fail_copies = capture_op.COPY_TRIES
    with pytest.raises(AdbError, match="No such file"):
        capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert not (tmp_path / capture_op.ARCHIVE_NAME).exists()
    assert phone.running == set() and phone.current == 0 and not phone.root and not phone.staged


def test_account_data_over_512_mib_is_refused_before_anything_is_copied(tmp_path, monkeypatch):
    phone = FakePhone()
    monkeypatch.setattr(capture_op, "_folders_size", lambda client, serial, paths: 600 * 1024 ** 2)
    with pytest.raises(capture_op.CaptureFailed, match=r"\(600 MiB\) is larger than 512 MiB"):
        capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert not any(call[0] == "shell" and call[1].startswith("tar ") for call in phone.calls)
    assert phone.running == set() and phone.current == 0 and not phone.root and not phone.staged


def test_a_bad_copy_saves_nothing_and_still_leaves_the_phone_on_the_owner(tmp_path):
    phone = FakePhone(corrupt_copy=True)
    with pytest.raises(capture_op.CaptureFailed, match="did not match"):
        capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert not (tmp_path / capture_op.ARCHIVE_NAME).exists()
    assert phone.running == set() and phone.current == 0 and not phone.root and not phone.staged


def test_without_rooted_debugging_nothing_is_touched(tmp_path):
    phone = FakePhone(rootable=False)
    with pytest.raises(capture_op.CaptureFailed, match="Rooted debugging"):
        capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert not any(call[0] in ("stop", "switch") for call in phone.calls)


MAGISK_SU = "/debug_ramdisk/su"


def test_a_phone_rooted_with_magisk_is_captured_through_su_without_touching_adb_root(tmp_path):
    phone = FakePhone(rootable=False, su=MAGISK_SU)
    origin = capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert origin["warnings"] == [] and (tmp_path / capture_op.ARCHIVE_NAME).exists()
    # ADB was never switched to root: the copy ran through su, and the pull as the shell user.
    assert not any(call[0] == "root" for call in phone.calls)
    assert any(call[0] == "su" and " && tar -cf " in call[1] for call in phone.calls)
    assert phone.running == set() and phone.current == 0 and not phone.staged


def test_magisk_refusing_root_to_adb_changes_nothing(tmp_path):
    phone = FakePhone(rootable=False, su=MAGISK_SU, su_granted=False)
    with pytest.raises(capture_op.CaptureFailed, match="allow Shell in Magisk"):
        capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert not any(call[0] in ("stop", "switch") for call in phone.calls)


def test_the_main_user_and_missing_users_are_refused(tmp_path):
    with pytest.raises(capture_op.CaptureFailed, match="main user"):
        capture_op.capture(FakePhone(), USB, 0, tmp_path, no_progress)
    with pytest.raises(capture_op.CaptureFailed, match="no longer exists"):
        capture_op.capture(FakePhone(), USB, 42, tmp_path, no_progress)


def test_a_user_that_will_not_stop_afterwards_is_reported(phone, tmp_path, monkeypatch):
    real_stop = phone.stop_user
    stops = []

    def flaky_stop(serial, user_id):
        stops.append(user_id)
        if user_id == 11 and stops.count(11) == 1:
            raise AdbError("user 11 would not stop")
        real_stop(serial, user_id)
    monkeypatch.setattr(phone, "stop_user", flaky_stop)
    origin = capture_op.capture(phone, USB, 11, tmp_path, no_progress)
    assert any("User 11 could not be stopped again" in warning for warning in origin["warnings"])
    # The final sweep still stops it: only the owner is left.
    assert phone.running == set() and phone.current == 0


def test_the_worker_reports_its_outcome_in_result_json(phone, tmp_path):
    assert capture_op.run_worker(["--serial", USB, "--user", "11", "--out", str(tmp_path)], client=phone) == 0
    assert capture_op.read_result(tmp_path)["status"] == "succeeded"
    assert capture_op.run_worker(["--serial", USB, "--user", "0", "--out", str(tmp_path)], client=phone) == 1
    failed = capture_op.read_result(tmp_path)
    assert failed["status"] == "failed" and "main user" in failed["error"]


# --- the job around it ------------------------------------------------------------------------------

def fake_worker(script: str):
    """A stand-in worker process running `script` with the staging folder as argv[1]."""
    def spawn(operation, phone_serial, user_id, staging, *extra):
        gated = 'import sys\nif sys.stdin.readline() != "start\\n": sys.exit(1)\n' + script
        return subprocess.Popen([sys.executable, "-c", gated, str(staging)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, start_new_session=True)
    return spawn


SUCCEEDING = f"""
import io, json, sys, tarfile, gzip
from pathlib import Path
out = Path(sys.argv[1])
print(json.dumps({{"event": "progress", "stage": "copying", "message": "Copying"}}), flush=True)
with tarfile.open(out / "backup.tar.gz", "w:gz") as tar:
    info = tarfile.TarInfo("data/data/{PACKAGE}/databases/db"); info.size = 2
    tar.addfile(info, io.BytesIO(b"db"))
(out / "result.json").write_text(json.dumps({{"status": "succeeded", "origin": {{"user_id": 11, "user_name": "u11",
    "user_serial": 111, "warnings": []}}}}))
"""
FAILING = 'import json, sys, pathlib; (pathlib.Path(sys.argv[1]) / "result.json").write_text(json.dumps({"status": "failed", "error": "Unlock this user"}))'
DYING = "import os; os._exit(9)"


def wait_finished(job_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = maintenance_jobs.get(job_id)
        if job["state"] != maintenance_jobs.RUNNING:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_worker_holds_the_controller_lock_and_cannot_start_on_eof(tmp_path, monkeypatch):
    fcntl = pytest.importorskip("fcntl")
    path = tmp_path / "controller.lock"
    monkeypatch.setattr(jobs, "CONTROLLER_LOCK", path)
    with path.open("a") as legacy:
        fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(jobs.PhoneBusy, match="Hybrid Phone Manager"):
            jobs._spawn(jobs.CAPTURE, USB, 11, tmp_path)
    proc = jobs._spawn(jobs.CAPTURE, USB, 11, tmp_path)
    try:
        with path.open("a") as legacy:
            with pytest.raises(BlockingIOError):
                fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
        output, _ = proc.communicate(timeout=10)  # EOF simulates the owner disappearing before it records the PID.
        assert proc.returncode != 0 and "did not authorize" in output
        assert not (tmp_path / capture_op.RESULT_NAME).exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    with path.open("a") as legacy:
        fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_capture_job_files_the_backup_and_frees_the_phone(phone, monkeypatch):
    monkeypatch.setattr(jobs, "_spawn", fake_worker(SUCCEEDING))
    job = jobs.start_capture(USB, 11, client=phone)
    assert job["state"] == "running" and android_devices.job_on(USB) == f"maintenance:capture:{job['id']}"
    assert not android_devices.hold_for_job(USB, "post:e1")  # automation waits
    done = wait_finished(job["id"])
    assert done["state"] == "succeeded" and done["result"]["filename"].startswith("facebook-user-11-v1-")
    assert any(message["text"] == "Copying" for message in done["messages"])
    [backup] = library.listing()
    assert backup["phone"] == USB and backup["user_id"] == 11 and backup["user_serial"] == 111 and backup["job_id"] == job["id"]
    assert (library.LIBRARY_DIR / f"{backup['id']}.tar.gz").is_file()
    assert not (library.LIBRARY_DIR / "staging" / job["id"]).exists()
    assert android_devices.job_on(USB) is None


def test_a_backup_of_another_user_than_requested_is_not_saved(phone, monkeypatch):
    monkeypatch.setattr(jobs, "_spawn", fake_worker(SUCCEEDING))  # the stand-in worker reports user 11
    done = wait_finished(jobs.start_capture(USB, 10, client=phone)["id"])
    assert done["state"] == "failed" and "different user" in done["error"]
    assert library.listing() == [] and android_devices.job_on(USB) is None


def test_a_reported_failure_frees_the_phone_and_files_nothing(phone, monkeypatch):
    monkeypatch.setattr(jobs, "_spawn", fake_worker(FAILING))
    done = wait_finished(jobs.start_capture(USB, 11, client=phone)["id"])
    assert done["state"] == "failed" and done["error"] == "Unlock this user"
    assert library.listing() == [] and android_devices.job_on(USB) is None


def test_a_worker_that_dies_without_a_result_keeps_the_phone_held(phone, monkeypatch):
    monkeypatch.setattr(jobs, "_spawn", fake_worker(DYING))
    done = wait_finished(jobs.start_capture(USB, 11, client=phone)["id"])
    assert done["state"] == "interrupted"
    assert phone_reservations.holder(USB)["state"] == phone_reservations.INTERRUPTED
    assert not android_devices.hold_for_job(USB, "post:e1")
    with pytest.raises(jobs.PhoneBusy, match="interrupted"):
        jobs.start_capture(USB, 10, client=phone)
    phone_reservations.clear_interrupted(USB)
    assert android_devices.hold_for_job(USB, "post:e1")


def test_a_capture_waits_for_nothing_and_says_who_has_the_phone(phone):
    assert android_devices.hold_for_job(USB, "post:e1")
    with pytest.raises(jobs.PhoneBusy, match="posting"):
        jobs.start_capture(USB, 11, client=phone)
    assert maintenance_jobs.jobs() == []  # a refused capture leaves no job behind


def test_a_capture_needs_usb_and_this_pc_as_primary(phone, monkeypatch):
    with pytest.raises(jobs.AdmissionRefused, match="by USB"):
        jobs.start_capture(USB, 11, client=FakePhone(connection="wifi"))

    def secondary(serial, client=None):
        raise ValueError("This phone is managed by Office PC.")
    monkeypatch.setattr(android_ownership, "ensure_primary", secondary)
    with pytest.raises(jobs.AdmissionRefused, match="Office PC"):
        jobs.start_capture(USB, 11, client=phone)
    assert android_devices.job_on(USB) is None


def restart(monkeypatch):
    monkeypatch.setattr(phone_reservations, "RUN_ID", "next-run")
    phone_reservations.reset_for_tests(phone_reservations.RESERVATIONS_FILE)
    maintenance_jobs.reset_for_tests(maintenance_jobs.JOBS_FILE)


def started_job(phone, monkeypatch, script):
    """A capture whose worker runs `script` and is never watched, as if the backend died at once."""
    monkeypatch.setattr(jobs, "_spawn", fake_worker(script))
    monkeypatch.setattr(jobs, "_watch_process", lambda job_id, proc: None)
    return jobs.start_capture(USB, 11, client=phone)


def test_after_a_restart_a_finished_worker_is_filed(phone, monkeypatch):
    job = started_job(phone, monkeypatch, SUCCEEDING)
    while phone_reservations.process_alive(maintenance_jobs.get(job["id"])["worker_pid"],
                                           maintenance_jobs.get(job["id"])["worker_started"]):
        time.sleep(0.05)
    restart(monkeypatch)
    phone_reservations.reconcile()
    assert jobs.reconcile() == []
    assert maintenance_jobs.get(job["id"])["state"] == "succeeded"
    assert len(library.listing()) == 1 and android_devices.job_on(USB) is None


def test_after_a_restart_a_running_worker_keeps_the_phone_until_it_ends(phone, monkeypatch, tmp_path):
    gate = tmp_path / "go"
    job = started_job(phone, monkeypatch, f"""
import pathlib, time, sys
while not pathlib.Path({str(gate)!r}).exists(): time.sleep(0.05)
""" + SUCCEEDING)
    restart(monkeypatch)
    phone_reservations.reconcile()
    assert jobs.reconcile() == [job["id"]]
    assert android_devices.job_on(USB) == f"maintenance:capture:{job['id']}"
    assert not android_devices.hold_for_job(USB, "post:e1")
    gate.touch()
    assert wait_finished(job["id"])["state"] == "succeeded"
    assert android_devices.job_on(USB) is None


def test_after_a_restart_a_dead_worker_without_a_result_is_interrupted(phone, monkeypatch):
    job = started_job(phone, monkeypatch, DYING)
    time.sleep(0.3)
    restart(monkeypatch)
    phone_reservations.reconcile()
    jobs.reconcile()
    assert maintenance_jobs.get(job["id"])["state"] == "interrupted"
    assert phone_reservations.holder(USB)["state"] == phone_reservations.INTERRUPTED


def test_filing_the_same_job_twice_keeps_one_backup(phone, tmp_path):
    for _ in range(2):
        archive = tmp_path / "a.tar.gz"
        archive.write_bytes(b"x")
        library.register("job1", archive, {"phone": USB, "user_id": 11})
    assert len(library.listing()) == 1


def test_capture_routes_answer_through_web_access_too(phone, monkeypatch):
    app = FastAPI()
    module_registry.include_modules(app)
    api = TestClient(app)
    assert api.get("/api/phone-manager/jobs", headers={GATEWAY_HEADER: "1"}).status_code == 200
    assert android_devices.hold_for_job(USB, "post:e1")
    monkeypatch.setattr(jobs, "AdbClient", lambda: phone)
    refused = api.post(f"/api/phone-manager/phones/{USB}/users/11/backups")
    assert refused.status_code == 409 and "posting" in refused.json()["detail"]


def test_a_phone_that_cannot_run_adb_as_root_is_refused_before_anything_changes(monkeypatch):
    from backend.modules.phone_manager import jobs
    phone = FakePhone(rootable=False)
    monkeypatch.setattr(jobs, "_live_device", lambda client, serial: {"state": "device", "connection": "usb"})
    monkeypatch.setattr(jobs.android_devices, "load_store", lambda: {"devices": {USB: {"label": "Pixel", "last_scan": {
        "users": [{"user_id": 11, "user_serial": 111}]}}}})
    monkeypatch.setattr(jobs.hybrid_library, "hybrid_running", lambda: None)
    with pytest.raises(jobs.AdmissionRefused, match="can't get root on this phone"):
        jobs.start_capture(USB, 11, client=phone)
    assert phone.calls == []
