import asyncio
import hashlib
import struct
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.main import app
from backend.routers import devices
from backend.services import android_live
from backend.services.adb_client import AdbError


def test_touch_message_matches_scrcpy_layout():
    data = android_live.pack_touch(android_live.ACTION_DOWN, 100, 200, 576, 1280)
    assert len(data) == 32
    assert struct.unpack(">BBqiiHHHII", data) == (2, 0, -2, 100, 200, 576, 1280, 0xFFFF, 0, 0)
    up = struct.unpack(">BBqiiHHHII", android_live.pack_touch(android_live.ACTION_UP, 9999, -5, 576, 1280))
    # Coordinates are clamped to the screen and lifting a finger has no pressure.
    assert up[3:5] == (575, 0) and up[7] == 0


def test_key_and_text_messages():
    assert android_live.pack_key(android_live.ACTION_DOWN, 4) == struct.pack(">BBiii", 0, 0, 4, 0, 0)
    assert android_live.control_messages({"type": "key", "keycode": 3}) == [
        struct.pack(">BBiii", 0, 0, 3, 0, 0), struct.pack(">BBiii", 0, 1, 3, 0, 0)]
    assert android_live.pack_text("héllo") == b"\x01\x00\x00\x00\x06" + "héllo".encode()


@pytest.mark.parametrize("message", [
    {"type": "key", "keycode": 999},
    {"type": "text", "text": ""},
    {"type": "text", "text": "x" * 301},
    {"type": "touch", "action": 7, "x": 1, "y": 1, "width": 10, "height": 10},
    {"type": "touch", "action": 0, "x": 1, "y": 1, "width": 0, "height": 10},
    {"type": "shell", "command": "rm -rf /"},
])
def test_unsupported_viewer_messages_are_rejected(message):
    with pytest.raises(ValueError):
        android_live.control_messages(message)


def test_codec_meta_and_server_command():
    assert android_live.parse_codec_meta(struct.pack(">III", 0x68323634, 576, 1280)) == {
        "codec": "h264", "width": 576, "height": 1280}
    with pytest.raises(android_live.LiveViewError):
        android_live.parse_codec_meta(struct.pack(">III", 0x68323635, 1, 1))
    command = android_live.server_command(0x1234abcd)
    assert command[:5] == [f"CLASSPATH={android_live.DEVICE_JAR}", "app_process", "/", "com.genymobile.scrcpy.Server",
                           android_live.SCRCPY_VERSION]
    assert "scid=1234abcd" in command and "audio=false" in command and "tunnel_forward=true" in command


def test_bundled_server_matches_pinned_digest():
    assert hashlib.sha256(android_live.SERVER_JAR.read_bytes()).hexdigest() == android_live.SERVER_SHA256


def test_live_websocket_requires_the_desktop_token(monkeypatch):
    monkeypatch.setenv("MANAGER_API_TOKEN", "secret-token")
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/api/devices/R58M12345ABC/live?access_token=wrong"):
            pass
    assert error.value.code == 1008


def test_live_websocket_accepts_the_token_header_from_the_dev_proxy(monkeypatch):
    monkeypatch.setenv("MANAGER_API_TOKEN", "secret-token")
    monkeypatch.setattr(android_live, "open_session", _no_phone)
    client = TestClient(app)
    with client.websocket_connect("/api/devices/R58M12345ABC/live", headers={"X-Manager-Token": "secret-token"}) as ws:
        assert ws.receive_json()["type"] == "status"
        assert ws.receive_json() == {"type": "error", "message": "no phone"}


def test_viewing_the_user_on_screen_streams_without_switching(monkeypatch):
    monkeypatch.setenv("MANAGER_API_TOKEN", "secret-token")
    monkeypatch.setattr(android_live, "open_session", _no_phone)
    monkeypatch.setattr(devices.android_devices, "show_if_on_screen", lambda serial, user_id: True)

    def no_switch(*args, **kwargs):
        raise AssertionError("the user on screen must not be switched to")
    monkeypatch.setattr(devices.android_devices, "switch_user", no_switch)
    client = TestClient(app)
    with client.websocket_connect("/api/devices/R58M12345ABC/live?user_id=10",
                                  headers={"X-Manager-Token": "secret-token"}) as ws:
        assert ws.receive_json() == {"type": "status", "message": "Starting the screen stream…"}
        assert ws.receive_json() == {"type": "error", "message": "no phone"}


def test_a_phone_busy_with_another_accounts_job_tells_the_viewer_to_wait(monkeypatch):
    monkeypatch.setenv("MANAGER_API_TOKEN", "secret-token")
    monkeypatch.setattr(devices.android_devices, "watch_job", lambda serial, user_id: False)

    def busy(serial, user_id):
        raise devices.android_devices.PhoneBusy("This phone is posting for P6_2. The screen opens when it finishes.")
    monkeypatch.setattr(devices.android_devices, "show_if_on_screen", busy)
    client = TestClient(app)
    with client.websocket_connect("/api/devices/R58M12345ABC/live?user_id=10",
                                  headers={"X-Manager-Token": "secret-token"}) as ws:
        assert ws.receive_json() == {"type": "busy", "message": "This phone is posting for P6_2. The screen opens when it finishes."}


def test_the_jobs_own_account_is_watched_without_switching_or_waking(monkeypatch):
    monkeypatch.setenv("MANAGER_API_TOKEN", "secret-token")
    monkeypatch.setattr(android_live, "open_session", _no_phone)
    monkeypatch.setattr(devices.android_devices, "watch_job", lambda serial, user_id: True)

    def untouched(*args, **kwargs):
        raise AssertionError("a phone running a job must not be switched or woken")
    monkeypatch.setattr(devices.android_devices, "show_if_on_screen", untouched)
    monkeypatch.setattr(devices.android_devices, "switch_user", untouched)
    client = TestClient(app)
    with client.websocket_connect("/api/devices/R58M12345ABC/live?user_id=11",
                                  headers={"X-Manager-Token": "secret-token"}) as ws:
        assert ws.receive_json() == {"type": "status", "message": "Starting the screen stream…"}
        assert ws.receive_json() == {"type": "error", "message": "no phone"}


def test_input_is_dropped_while_a_job_drives_the_phone(monkeypatch):
    holders = {"R58M12345ABC": "post:e1"}
    monkeypatch.setattr(devices.android_devices, "job_on", lambda serial: holders.get(serial))
    touch = {"type": "touch", "action": 0, "x": 1, "y": 1, "width": 2, "height": 2}
    assert devices._input_allowed("R58M12345ABC", touch) is False
    assert devices._input_allowed("R58M12345ABC", {"type": "key", "keycode": 4}) is False
    assert devices._input_allowed("R58M12345ABC", {"type": "reset_video"}) is True
    holders.clear()  # the job finished
    assert devices._input_allowed("R58M12345ABC", touch) is True


def test_viewer_hears_when_a_job_starts_and_stops_driving_the_phone(monkeypatch):
    readings = iter([None, "post:e1", "post:e1", None])
    sent = []

    def job_on(serial):
        value = next(readings, StopAsyncIteration)
        if value is StopAsyncIteration:
            raise asyncio.CancelledError
        return value
    monkeypatch.setattr(devices.android_devices, "job_on", job_on)
    monkeypatch.setattr(devices.android_devices, "view_only_message", lambda serial: "Posting for P6_5. View only until it finishes.")
    monkeypatch.setattr(devices, "JOB_WATCH_INTERVAL_S", 0)

    class Socket:
        async def send_json(self, message):
            sent.append(message)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(devices._watch_job(Socket(), "R58M12345ABC"))
    assert sent == [{"type": "view_only", "on": True, "message": "Posting for P6_5. View only until it finishes."},
                    {"type": "view_only", "on": False, "message": None}]


async def _no_phone(serial):
    raise android_live.LiveViewError("no phone")


def test_reset_video_asks_the_phone_for_a_new_key_frame():
    assert android_live.control_messages({"type": "reset_video"}) == [bytes([17])]


def test_stream_keeps_the_phone_awake():
    assert "stay_awake=true" in android_live.server_command(1)


def test_job_stream_leaves_stay_awake_alone():
    assert not any(arg.startswith("stay_awake") for arg in android_live.server_command(1, 5, stay_awake=False))


class _StayOnPhone:
    def __init__(self, value):
        self.value, self.puts = value, []

    def setting(self, _serial, namespace, key, user_id=None):
        assert (namespace, key, user_id) == ("global", "stay_on_while_plugged_in", None)
        return self.value

    def put_setting(self, _serial, namespace, key, value, user_id=None):
        self.puts.append((namespace, key, value))
        self.value = value


def test_leftover_stay_awake_is_turned_off():
    phone = _StayOnPhone("7")
    android_live.clear_stay_awake(phone, "serial")
    assert phone.puts == [("global", "stay_on_while_plugged_in", "0")]


def test_stay_awake_already_off_is_not_written():
    for value in ("0", None):
        phone = _StayOnPhone(value)
        android_live.clear_stay_awake(phone, "serial")
        assert phone.puts == []


def test_viewer_hears_only_when_the_screen_changes(monkeypatch):
    # The last reading is an error the watcher does not catch, which ends its loop.
    readings = iter([True, False, False, AdbError("slow"), None, True, RuntimeError("done")])

    def screen_awake(_serial):
        reading = next(readings)
        if isinstance(reading, Exception):
            raise reading
        return reading

    sent = []

    class Socket:
        async def send_json(self, message):
            sent.append(message)

    monkeypatch.setattr(devices, "SCREEN_POLL_S", 0)
    monkeypatch.setattr(devices, "SCREEN_WAKE_GRACE_S", 0)
    session = SimpleNamespace(serial="PHONE", client=SimpleNamespace(screen_awake=screen_awake))
    with pytest.raises(RuntimeError, match="done"):
        asyncio.run(devices._watch_screen(Socket(), session))
    assert sent == [{"type": "screen", "awake": False}, {"type": "screen", "awake": True}]


def test_screen_that_sleeps_as_the_stream_starts_is_woken_without_telling_the_viewer(monkeypatch):
    readings = iter([False, True, RuntimeError("done")])
    woken, sent = [], []

    def screen_awake(_serial):
        reading = next(readings)
        if isinstance(reading, Exception):
            raise reading
        return reading

    class Socket:
        async def send_json(self, message):
            sent.append(message)

    monkeypatch.setattr(devices, "SCREEN_POLL_S", 0)
    session = SimpleNamespace(serial="PHONE", client=SimpleNamespace(screen_awake=screen_awake, wake_screen=woken.append))
    with pytest.raises(RuntimeError, match="done"):
        asyncio.run(devices._watch_screen(Socket(), session))
    assert woken == ["PHONE"] and sent == []


def test_stream_start_wakes_the_phone_first():
    woken = []

    def wake_screen(serial):
        woken.append(serial)
        raise android_live.LiveViewError("stop after waking")

    with pytest.raises(android_live.LiveViewError):
        asyncio.run(android_live.LiveSession("PHONE", SimpleNamespace(wake_screen=wake_screen)).start())
    assert woken == ["PHONE"]


def _clipboard_session(*replies):
    """A session whose phone answers each clipboard read with the next reply (an exception is raised)."""
    replies = list(replies)

    def foreground_clipboard(serial):
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply
    return SimpleNamespace(serial="PHONE", client=SimpleNamespace(foreground_clipboard=foreground_clipboard))


def test_copy_from_phone_reads_the_clipboard_of_the_user_on_screen():
    seen = {}
    session = _clipboard_session((12, "copied on the phone"))
    assert asyncio.run(devices._phone_clipboard(session, seen)) == {"type": "clipboard", "text": "copied on the phone"}
    assert seen["last"] == (12, "copied on the phone")  # the watcher does not send it a second time
    assert asyncio.run(devices._phone_clipboard(_clipboard_session((12, None))))["text"] is None
    refused = _clipboard_session(ValueError("The phone refused to read its clipboard"))
    assert asyncio.run(devices._phone_clipboard(refused)) == {
        "type": "clipboard", "text": None, "message": "The phone refused to read its clipboard"}


def test_copy_from_phone_never_reads_while_adb_runs_as_root():
    reply = asyncio.run(devices._phone_clipboard(_clipboard_session(None)))
    assert reply == {"type": "clipboard", "text": None, "message": devices.android_devices.ROOT_MESSAGE}


def test_only_a_new_copy_on_the_phone_reaches_the_pc(monkeypatch):
    monkeypatch.setattr(devices, "CLIPBOARD_POLL_S", 0)
    sent = []

    class Socket:
        async def send_json(self, message):
            sent.append(message)
            if len(sent) == 2:
                raise WebSocketDisconnect()
    session = _clipboard_session(
        (12, "already there"),       # opening the viewer: remembered, not sent
        (12, "already there"),
        AdbError("slow phone"),      # skipped
        (12, "new copy"),            # sent
        (13, "other user's text"),   # another user came on screen: remembered
        None,                        # ADB root: nothing read
        (13, "other user's text"),
        (13, "second copy"))         # sent
    with pytest.raises(WebSocketDisconnect):
        asyncio.run(devices._watch_clipboard(Socket(), session, {}))
    assert sent == [{"type": "clipboard", "text": "new copy", "auto": True},
                    {"type": "clipboard", "text": "second copy", "auto": True}]
