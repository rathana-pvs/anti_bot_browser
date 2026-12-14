"""Phase 1 of the mini app plan: one durable, atomic reservation per physical phone, shared by
automation and maintenance, and Phone Manager routes kept off the LAN web gateway."""
import asyncio
import json
import os
import sys
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401 (registers it)
from backend.services import android_devices, android_jobs
from backend.services.adb_client import AdbError
from backend.services.web_gateway import GATEWAY_HEADER

USB = "R58M12345ABC"
WIFI = "192.168.1.20:5555"


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """One phone remembered under its hardware serial, with a Wi-Fi alias."""
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    android_devices.DEVICES_FILE.write_text(json.dumps(
        {"devices": {USB: {"serial": USB, "aliases": [USB, WIFI]}}}))
    monkeypatch.setattr(android_devices, "_switch_locks", {})
    return USB


def restart_backend(monkeypatch):
    """What a new backend run sees: only the file, under a new run ID."""
    monkeypatch.setattr(phone_reservations, "RUN_ID", "next-run")
    phone_reservations.reset_for_tests(phone_reservations.RESERVATIONS_FILE)


def hold_maintenance(serial):
    return phone_reservations.acquire(serial, "maintenance:test", recovery=phone_reservations.REVIEW)


def test_only_one_of_many_simultaneous_holders_gets_the_phone(phone):
    start = threading.Barrier(12)
    won = []

    def take(index):
        start.wait()
        if android_devices.hold_for_job(USB if index % 2 else WIFI, f"post:{index}"):
            won.append(index)
    threads = [threading.Thread(target=take, args=(index,)) for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(won) == 1
    assert android_devices.job_on(USB) == f"post:{won[0]}"


def test_a_refused_holder_learns_who_has_the_phone(phone):
    assert hold_maintenance(WIFI)[0]
    acquired, current = phone_reservations.acquire(USB, "post:e1")
    assert not acquired
    assert current["holder"] == "maintenance:test"


def test_maintenance_blocks_automation_and_manual_control_through_any_alias(phone):
    assert hold_maintenance(WIFI)[0]
    assert not android_devices.hold_for_job(USB, "post:e1")
    with pytest.raises(android_devices.PhoneBusy, match="under maintenance"):
        with android_devices.phone_lock(USB):
            pass
    assert phone_reservations.release(USB, "maintenance:test")
    assert android_devices.hold_for_job(USB, "post:e1")


def test_a_late_release_never_frees_another_holders_phone(phone):
    assert android_devices.hold_for_job(USB, "post:new")
    android_devices.release_job(WIFI, "post:old")
    assert android_devices.job_on(USB) == "post:new"


def test_a_job_waits_while_the_phone_is_switching_users_by_hand(phone):
    with android_devices.phone_lock(USB):
        assert not android_devices.hold_for_job(WIFI, "post:e1")
    assert android_devices.hold_for_job(WIFI, "post:e1")
    with pytest.raises(android_devices.PhoneBusy):
        with android_devices.phone_lock(USB):
            pass


def test_a_second_manual_switch_is_refused(phone):
    with android_devices.phone_lock(USB):
        with pytest.raises(AdbError, match="already switching"):
            with android_devices.phone_lock(WIFI):
                pass


def test_interrupted_maintenance_keeps_the_phone_after_a_restart_until_cleared(phone, monkeypatch):
    assert hold_maintenance(USB)[0]
    restart_backend(monkeypatch)
    [kept] = phone_reservations.reconcile()
    assert kept["state"] == phone_reservations.INTERRUPTED
    assert not android_devices.hold_for_job(WIFI, "post:e1")
    assert not phone_reservations.release(USB, "maintenance:test")  # only an explicit clear frees it
    phone_reservations.clear_interrupted(USB)
    assert android_devices.hold_for_job(WIFI, "post:e1")


def test_a_job_from_the_last_run_is_released_once_its_runner_is_gone(phone, monkeypatch):
    assert android_devices.hold_for_job(USB, "post:e1")
    restart_backend(monkeypatch)
    assert phone_reservations.reconcile() == []
    assert android_devices.hold_for_job(USB, "post:e2")


def test_a_job_whose_runner_outlived_the_backend_keeps_the_phone(phone, monkeypatch):
    assert android_devices.hold_for_job(USB, "post:e1")
    android_devices.attach_job_process(WIFI, "post:e1", os.getpid())  # this process stands in for the runner
    restart_backend(monkeypatch)
    [kept] = phone_reservations.reconcile()
    assert kept["holder"] == "post:e1"
    assert not android_devices.hold_for_job(USB, "post:e2")


def test_a_reused_process_id_does_not_keep_the_phone(phone, monkeypatch):
    assert android_devices.hold_for_job(USB, "post:e1")
    android_devices.attach_job_process(USB, "post:e1", os.getpid())
    record = phone_reservations._load()[USB]
    record["pid_started"] -= 3600  # recorded runner started an hour before the process now using its PID
    phone_reservations._save()
    restart_backend(monkeypatch)
    assert phone_reservations.reconcile() == []


def test_the_phone_runner_is_recorded_on_its_reservation(phone, tmp_path, monkeypatch):
    script = tmp_path / "runner.py"
    script.write_text('import json; print(json.dumps({"status": "published"}))\n')
    monkeypatch.setattr(android_jobs, "AUTOMATION_PYTHON", sys.executable)
    monkeypatch.setattr(android_jobs, "PHONE_RUNNER", script)
    assert android_devices.hold_for_job(USB, "post:e1")
    record = {"profile_id": "phone_1", "logs": []}
    result = asyncio.run(android_jobs._run_runner([], record, lambda event: None, (WIFI, "post:e1")))
    assert result == {"status": "published"}
    stored = json.loads(phone_reservations.RESERVATIONS_FILE.read_text())["reservations"][0]
    assert isinstance(stored["pid"], int) and stored["pid_started"]


def guarded_app():
    app = FastAPI()
    app.include_router(module_registry.router)
    module_registry.include_modules(app)
    return TestClient(app)


def test_phone_manager_routes_answer_on_this_pc_only(phone):
    hold_maintenance(USB)
    client = guarded_app()
    local = client.get("/api/phone-manager/reservations")
    assert local.status_code == 200
    assert local.json()[0]["holder"] == "maintenance:test"
    assert "pid" not in local.json()[0]
    assert client.get("/api/phone-manager/reservations", headers={GATEWAY_HEADER: "1"}).status_code == 403
    assert client.post(f"/api/phone-manager/reservations/{USB}/clear", headers={GATEWAY_HEADER: "1"}).status_code == 403


def test_the_module_list_says_phone_manager_is_desktop_only_from_the_web(phone):
    client = guarded_app()
    [local] = [m for m in client.get("/api/modules").json() if m["id"] == "phone_manager"]
    [remote] = [m for m in client.get("/api/modules", headers={GATEWAY_HEADER: "1"}).json() if m["id"] == "phone_manager"]
    assert local["available"] and local["access"] == module_registry.DESKTOP_ONLY
    assert not remote["available"] and remote["reason"]


def test_clearing_needs_an_interrupted_reservation(phone, monkeypatch):
    client = guarded_app()
    assert android_devices.hold_for_job(USB, "post:e1")
    assert client.post(f"/api/phone-manager/reservations/{WIFI}/clear").status_code == 409
    android_devices.release_job(USB, "post:e1")
    hold_maintenance(USB)
    restart_backend(monkeypatch)
    assert client.post(f"/api/phone-manager/reservations/{WIFI}/clear").json()["state"] == "interrupted"
    assert phone_reservations.reservations() == []


def test_interrupted_reservation_cannot_be_cleared_while_its_worker_is_alive(phone):
    assert hold_maintenance(USB)[0]
    phone_reservations.attach_process(USB, "maintenance:test", os.getpid())
    assert phone_reservations.interrupt(USB, "maintenance:test")
    with pytest.raises(phone_reservations.ReservationError, match="worker is still running"):
        phone_reservations.clear_interrupted(WIFI)
    assert phone_reservations.holder(USB)["holder"] == "maintenance:test"
