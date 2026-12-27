"""The rule: no Android user is used while the phone's ADB runs as root.

Queued jobs wait instead of starting, manual switching and opening refuse with the reason, and a
backup capture leaves users stopped rather than start them while ADB is still root."""
import json

import pytest

from backend.modules.phone_manager.operations import capture as capture_op
from backend.services import android_devices
from backend.services.adb_client import AdbError
from backend.tests.test_phone_manager_capture import USB, FakePhone, no_progress

# Taken at import, before the autouse fixture swaps in its stand-in.
_real_phone_connected_now = android_devices.phone_connected_now

REAL_ROOT_CHECK = android_devices.adb_root_active  # conftest turns it off for every other test


class RootablePhone:
    def __init__(self, root):
        self.root = root

    def shell(self, serial, *command, timeout=None):
        assert command == ("id",)
        return "uid=0(root) gid=0(root)" if self.root else "uid=2000(shell) gid=2000(shell)"


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    android_devices.DEVICES_FILE.write_text(json.dumps({"devices": {USB: {"serial": USB, "aliases": [USB]}}}))
    monkeypatch.setattr(android_devices, "_switch_locks", {})
    monkeypatch.setattr(android_devices, "adb_root_active", REAL_ROOT_CHECK)
    device = RootablePhone(root=True)
    monkeypatch.setattr(android_devices, "_client", lambda: device)
    return device


def test_a_rooted_phone_cannot_be_switched_or_opened(phone):
    with pytest.raises(android_devices.PhoneRooted, match="running as root"):
        with android_devices.phone_lock(USB):
            pass
    # A queued job's own switch is refused too.
    with pytest.raises(android_devices.PhoneRooted):
        with android_devices.phone_lock(USB, job=True):
            pass


def test_queued_jobs_wait_while_the_phone_is_rooted(phone):
    assert not android_devices.hold_for_job(USB, "post:e1")
    assert android_devices.job_on(USB) is None  # nothing reserved, so the job just stays pending
    phone.root = False
    assert android_devices.hold_for_job(USB, "post:e1")


def test_the_phone_is_usable_again_once_root_is_off(phone):
    phone.root = False
    with android_devices.phone_lock(USB):
        pass


def test_rooted_counts_as_busy_so_the_live_view_retries(phone):
    assert issubclass(android_devices.PhoneRooted, android_devices.PhoneBusy)


def test_a_phone_that_cannot_be_asked_is_not_treated_as_rooted(monkeypatch):
    class Unreachable:
        def shell(self, serial, *command, timeout=None):
            raise AdbError("device offline")
    assert REAL_ROOT_CHECK(USB, Unreachable()) is False


def test_a_capture_leaves_users_stopped_when_adb_stays_root(tmp_path):
    fake = FakePhone()
    real_set = fake.set_adb_root

    def stuck(serial, enabled):
        if enabled:
            real_set(serial, True)
        else:
            fake.calls.append(("root", False))  # unroot "succeeds" but adbd stays root
    fake.set_adb_root = stuck
    origin = capture_op.capture(fake, USB, 11, tmp_path, no_progress)
    assert fake.root and fake.running == set()  # nobody started again while root
    assert any("still running as root" in warning for warning in origin["warnings"])
    assert not any(call == ("start", 10) or call == ("start", 12) for call in fake.calls)


def test_a_capture_on_an_already_rooted_phone_does_not_start_users_afterwards(tmp_path):
    fake = FakePhone()
    fake.root = True
    origin = capture_op.capture(fake, USB, 11, tmp_path, no_progress)
    assert ("root", False) not in fake.calls  # it was root before; left as found
    assert fake.running == set() and any("still running as root" in warning for warning in origin["warnings"])


def test_posts_and_warming_wait_in_the_queue_while_the_phone_is_rooted(phone, monkeypatch):
    from backend.services import android_jobs, queue_eta
    config = {"runtime": {"kind": "android_user", "device_serial": USB, "android_user_id": 10}}
    assert not android_devices.hold_for_job(USB, "post:e1")  # the claim asks the phone and finds root
    assert queue_eta._phone_rooted(config) is True
    assert queue_eta._phone_rooted({"runtime": {}}) is False  # a PC account never waits for root
    assert android_jobs._wait_message(USB).startswith("ADB on the phone runs as root")
    # Auto warming does not pick an account on a rooted phone.
    monkeypatch.setattr("backend.services.android_setup.is_set_up", lambda config: True)
    assert android_jobs.can_take_auto_visit(config) is False


def test_only_a_claim_asks_about_root_and_the_queue_remembers_its_answer(phone, monkeypatch):
    asked = []
    real_shell = phone.shell
    phone.shell = lambda serial, *command, timeout=None: asked.append(command) or real_shell(serial, *command)
    assert android_devices.phone_rooted(USB) is False and asked == []  # waiting items never ask the phone
    assert not android_devices.hold_for_job(USB, "post:e1")
    assert asked == [("id",)]
    phone.root = False
    assert android_devices.phone_rooted(USB) is True and asked == [("id",)]  # remembered, not asked again
    clock = android_devices.time.monotonic() + android_devices._ROOT_CACHE_S + 1
    monkeypatch.setattr(android_devices.time, "monotonic", lambda: clock)
    assert android_devices.phone_rooted(USB) is False  # the next claim may ask again
    assert android_devices.hold_for_job(USB, "post:e1")


def test_an_unplugged_phone_is_not_reserved_and_its_job_waits(monkeypatch):
    """Media Stream, December 2026: the phone dropped off USB and each queued job failed on its first adb
    call. Now the phone is not reserved, the job waits, and its reason says why."""
    from backend.services import android_devices, android_jobs
    monkeypatch.setattr(android_devices, "phone_connected_now", lambda serial, client=None: False)
    assert android_devices.hold_for_job("1A211FDF6002DN", "post:x", "profile_1") is False
    assert android_devices.phone_offline("1A211FDF6002DN") is True
    assert android_jobs._wait_message("1A211FDF6002DN") == android_devices.OFFLINE_MESSAGE


def test_a_connected_phone_is_reserved(monkeypatch):
    from backend.services import android_devices
    monkeypatch.setattr(android_devices, "phone_connected_now", lambda serial, client=None: True)
    assert android_devices.hold_for_job("1A211FDF6002DN", "post:x", "profile_1") is True
    assert android_devices.phone_offline("1A211FDF6002DN") is False


def test_one_phone_list_answers_the_connection_check_for_every_phone(monkeypatch):
    listed = []

    class Phones:
        def devices(self):
            listed.append(1)
            return [{"serial": "PHONEA1", "state": "device"}, {"serial": "PHONEB2", "state": "offline"}]
    monkeypatch.setattr(android_devices, "phone_connected_now", _real_phone_connected_now)
    monkeypatch.setattr(android_devices, "_client", lambda: Phones())
    monkeypatch.setattr(android_devices, "canonical_serial", lambda serial, devices=None: serial)
    monkeypatch.setattr(android_devices, "load_store", lambda: {"devices": {}})
    assert android_devices.phone_offline("PHONEA1") is False
    assert android_devices.phone_offline("PHONEB2") is True
    assert android_devices.phone_offline("PHONEC3") is True
    assert len(listed) == 1
