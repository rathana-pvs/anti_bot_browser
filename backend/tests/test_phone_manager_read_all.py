"""Phone Manager: read every Android user on a phone, one after another."""
import threading

import pytest

from backend.core.jobs import maintenance_jobs
from backend.modules.phone_manager import jobs, read_all
from backend.services import android_devices


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(read_all, "POLL_SECONDS", 0)
    monkeypatch.setattr(read_all, "_runs", {})
    store = {"devices": {"PHONE1": {"label": "Pixel", "last_scan": {"users": [
        {"user_id": 0, "user_serial": 0}, {"user_id": 10, "user_serial": 110, "name": "A"},
        {"user_id": 11, "user_serial": 111, "name": "B"}, {"user_id": 12, "user_serial": None, "name": "Unverified"},
        {"user_id": 13, "user_serial": 113, "name": "C"}]}}}}
    monkeypatch.setattr(android_devices, "load_store", lambda: store)
    state = {"started": [], "jobs": {}, "busy": 0, "refuse": set(), "fail": set(), "running": set()}
    lock = threading.Lock()

    def start_read(phone, user_id):
        with lock:
            if state["running"]:
                raise AssertionError("two reads at once")
            if state["busy"]:
                state["busy"] -= 1
                raise jobs.PhoneBusy("Phone Manager is already working on this phone.")
            if user_id in state["refuse"]:
                raise jobs.AdmissionRefused("Connect the phone by USB.")
            job_id = f"job{user_id}"
            state["started"].append(user_id)
            state["running"].add(job_id)
            state["jobs"][job_id] = {"id": job_id, "state": maintenance_jobs.RUNNING, "polls": 0}
            return {"id": job_id}

    def get(job_id):
        with lock:
            job = state["jobs"][job_id]
            job["polls"] += 1
            if job["polls"] >= 2:  # finishes after a poll
                state["running"].discard(job_id)
                failed = int(job_id[3:]) in state["fail"]
                job.update(state=maintenance_jobs.FAILED if failed else maintenance_jobs.SUCCEEDED,
                           error="Facebook is not installed for this user." if failed else None)
            return dict(job)
    monkeypatch.setattr(jobs, "start_read", start_read)
    monkeypatch.setattr(maintenance_jobs, "get", get)
    return state


def run(serial="PHONE1"):
    read_all.start(serial)
    return wait_finished(serial)


def wait_finished(serial="PHONE1"):
    """Waits for the run's thread to finish. A test must not end before it does: the thread's last
    update would then reach the module's own `_runs`, which the fixture swapped back, and raise."""
    for _ in range(500):
        current = read_all.status(serial)
        if not current["running"]:
            return current
        threading.Event().wait(0.01)
    raise AssertionError("read all did not finish")


def test_every_verified_user_except_the_owner_is_read_in_turn(env):
    result = run()
    assert env["started"] == [10, 11, 13]
    assert (result["total"], result["done"], result["failed"]) == (3, 3, [])
    assert result["queue"] == [10, 11, 13]


def test_a_busy_phone_is_waited_for_and_problems_do_not_stop_the_rest(env):
    env["busy"], env["refuse"], env["fail"] = 2, {11}, {13}
    result = run()
    assert env["started"] == [10, 13]
    assert [(row["user_id"], row["error"]) for row in result["failed"]] == [
        (11, "Connect the phone by USB."), (13, "Facebook is not installed for this user.")]


def test_one_run_per_phone_and_none_without_users(env, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(read_all, "_read_one", lambda *args: gate.wait(5) and None)
    read_all.start("PHONE1")
    with pytest.raises(jobs.PhoneBusy):
        read_all.start("PHONE1")
    gate.set()
    assert wait_finished()["done"] == 3
    with pytest.raises(jobs.AdmissionRefused, match="scan the phone"):
        read_all.start("OTHER")
