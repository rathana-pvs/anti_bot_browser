"""A phone that just restarted: queued jobs wait instead of failing.

While Android starts it lists no users and refuses every user switch (`UserSwitchabilityResult=4`, the
owner user not unlocked yet), and for a while after it each user's proxy is still coming up."""
import json

import pytest

from backend.services import adb_client, android_devices
from backend.services.adb_client import AdbError, parse_startup_state

USB = "R58M12345ABC"
REAL_STARTUP_STATE = android_devices.phone_startup_state  # conftest turns it off for every other test


def _answer(boot="1", uptime="5000.12 9000.00", owner="[UserState: mState=RUNNING_UNLOCKED]"):
    return f"boot={boot}\nuptime={uptime}\nowner={owner}\n"


class RestartingPhone:
    def __init__(self):
        self.reply = _answer()
        self.asked = 0

    def shell(self, serial, *command, timeout=None):
        if command == ("id",):
            return "uid=2000(shell) gid=2000(shell)"
        assert command == (adb_client.STARTUP_COMMAND,)
        self.asked += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    android_devices.DEVICES_FILE.write_text(json.dumps({"devices": {USB: {"serial": USB, "aliases": [USB]}}}))
    monkeypatch.setattr(android_devices, "_switch_locks", {})
    monkeypatch.setattr(android_devices, "phone_startup_state", REAL_STARTUP_STATE)
    device = RestartingPhone()
    monkeypatch.setattr(android_devices, "_client", lambda: device)
    yield device
    android_devices.release_job(USB)


@pytest.mark.parametrize("reply, starting", [
    (_answer(), False),
    (_answer(boot=""), True),  # sys.boot_completed is not set yet
    (_answer(owner="[UserState: mState=RUNNING_LOCKED]"), True),  # what UserSwitchabilityResult=4 means
    (_answer(owner="[UserState: mState=RUNNING_UNLOCKING]"), True),
    (_answer(owner="User is not started: 0"), True),
    (_answer(owner="cmd: Can't find service: activity"), True),  # Android itself restarting
    (_answer(owner="Unknown command: get-started-user-state"), False),  # an older phone is not held back
    ("", False),
])
def test_startup_answers(reply, starting):
    assert parse_startup_state(reply)["starting"] is starting


def test_uptime_is_read():
    assert parse_startup_state(_answer(uptime="42.50 80.00"))["uptime_s"] == 42.5
    assert parse_startup_state(_answer(uptime=""))["uptime_s"] is None


def test_a_started_phone_takes_the_job(phone):
    assert android_devices.hold_for_job(USB, "post:e1")
    assert not android_devices.phone_starting(USB)


def test_jobs_wait_while_the_owner_user_is_locked(phone):
    phone.reply = _answer(owner="[UserState: mState=RUNNING_LOCKED]")
    assert not android_devices.hold_for_job(USB, "post:e1")
    assert android_devices.job_on(USB) is None  # nothing reserved: the job stays pending
    assert android_devices.phone_starting(USB)


def test_jobs_wait_a_while_after_the_phone_booted(phone):
    phone.reply = _answer(uptime="40.00 60.00")  # booted and unlocked, proxies maybe not up yet
    assert not android_devices.hold_for_job(USB, "post:e1")
    phone.reply = _answer(uptime=f"{android_devices.STARTUP_SETTLE_S + 1} 0")
    assert android_devices.hold_for_job(USB, "post:e1")


def test_jobs_wait_a_while_after_android_alone_restarted(phone, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(android_devices.time, "monotonic", lambda: clock[0])
    phone.reply = _answer(owner="cmd: Can't find service: activity")
    assert not android_devices.hold_for_job(USB, "post:e1")
    # Back up, but the boot clock never stopped: the settle time runs from when it was seen starting.
    phone.reply = _answer()
    clock[0] += 30
    assert not android_devices.hold_for_job(USB, "post:e1")
    clock[0] += android_devices.STARTUP_SETTLE_S
    assert android_devices.hold_for_job(USB, "post:e1")


def test_a_phone_that_cannot_be_asked_is_not_held_back(phone):
    phone.reply = AdbError("device offline")
    assert android_devices.hold_for_job(USB, "post:e1")


def test_the_wait_is_explained(phone):
    from backend.services import android_jobs
    phone.reply = _answer(boot="0")
    android_devices.hold_for_job(USB, "post:e1")
    assert android_jobs._wait_message(USB) == android_devices.STARTING_MESSAGE


def test_the_scheduler_never_asks_the_phone(phone):
    phone.reply = _answer(boot="0")
    android_devices.hold_for_job(USB, "post:e1")
    asked = phone.asked
    for _ in range(5):
        assert android_devices.phone_starting(USB)
    assert phone.asked == asked
