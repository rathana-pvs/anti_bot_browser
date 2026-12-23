"""Phone Manager: restore several backups into users of one phone, one after another."""
import threading

import pytest

from backend.core.jobs import maintenance_jobs
from backend.modules.phone_manager import jobs, library, restore_many


@pytest.fixture
def env(monkeypatch, tmp_path):
    library.reset_for_tests(tmp_path / "pm_backups")
    monkeypatch.setattr(restore_many, "POLL_SECONDS", 0)
    monkeypatch.setattr(restore_many, "_runs", {})
    state = {"started": [], "jobs": {}, "busy": 0, "refuse": set(), "fail": set(), "running": set()}
    lock = threading.Lock()

    def start_restore(phone, user_id, source, backup_id, *, replace_account=False, new_account=None,
                      expected_user_serial=None):
        with lock:
            if state["running"]:
                raise AssertionError("two restores at once")
            if state["busy"]:
                state["busy"] -= 1
                raise jobs.PhoneBusy("Phone Manager is already working on this phone.")
            if user_id in state["refuse"]:
                raise jobs.AdmissionRefused("Confirm that restoring another identity unlinks that account.")
            job_id = f"job{user_id}"
            state["started"].append((user_id, source, backup_id, replace_account, expected_user_serial))
            state["running"].add(job_id)
            state["jobs"][job_id] = {"id": job_id, "state": maintenance_jobs.RUNNING, "polls": 0}
            return {"id": job_id}

    def get(job_id):
        with lock:
            job = state["jobs"][job_id]
            job["polls"] += 1
            if job["polls"] >= 2:
                state["running"].discard(job_id)
                failed = int(job_id[3:]) in state["fail"]
                job.update(state=maintenance_jobs.FAILED if failed else maintenance_jobs.SUCCEEDED,
                           error="Facebook is not installed for this user." if failed else None)
            return dict(job)
    monkeypatch.setattr(jobs, "start_restore", start_restore)
    monkeypatch.setattr(maintenance_jobs, "get", get)
    return state


def item(backup_id, user_id, replace=False):
    return {"backup_id": backup_id, "user_id": user_id, "user_serial": 100 + user_id, "replace_account": replace}


def run(items, serial="PHONE1"):
    restore_many.start(serial, items)
    return wait_finished(serial)


def wait_finished(serial="PHONE1"):
    """Waits for the run's thread to finish. A test must not end before it does: the thread's last
    update would then reach the module's own `_runs`, which the fixture swapped back, and raise."""
    for _ in range(500):
        current = restore_many.status(serial)
        if not current["running"]:
            return current
        threading.Event().wait(0.01)
    raise AssertionError("restores did not finish")


def test_each_backup_is_restored_into_its_user_in_turn(env):
    result = run([item("b1", 10), item("b2", 11, replace=True)])
    assert env["started"] == [(10, "phone_manager", "b1", False, 110), (11, "phone_manager", "b2", True, 111)]
    assert (result["total"], result["done"], result["failed"]) == (2, 2, [])
    assert result["queue"] == [{"user_id": 10, "backup_id": "b1"}, {"user_id": 11, "backup_id": "b2"}]


def test_a_busy_phone_is_waited_for_and_problems_do_not_stop_the_rest(env):
    env["busy"], env["refuse"], env["fail"] = 2, {11}, {12}
    result = run([item("b1", 10), item("b2", 11), item("b3", 12)])
    assert [started[0] for started in env["started"]] == [10, 12]
    assert [(row["user_id"], row["backup_id"]) for row in result["failed"]] == [(11, "b2"), (12, "b3")]


def test_each_user_and_backup_once_never_the_owner_and_one_run_per_phone(env, monkeypatch):
    for items in ([], [item("b1", 10), item("b2", 10)], [item("b1", 10), item("b1", 11)], [item("b1", 0)]):
        with pytest.raises(jobs.AdmissionRefused):
            restore_many.start("PHONE1", items)
    gate = threading.Event()
    monkeypatch.setattr(restore_many, "_restore_one", lambda *args: gate.wait(5) and None)
    restore_many.start("PHONE1", [item("b1", 10)])
    with pytest.raises(jobs.PhoneBusy):
        restore_many.start("PHONE1", [item("b2", 11)])
    gate.set()
    assert wait_finished()["done"] == 1
