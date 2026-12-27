import pytest

from backend.services import adb_client


PRIVACY_OK = """location=false 
op_COARSE_LOCATION=COARSE_LOCATION: ignore; rejectTime=+3m12s ago 
op_FINE_LOCATION=FINE_LOCATION: ignore 
wifi_scan=0 
ble_scan=0 
mobile_data=0 
sim_state=ABSENT,ABSENT 
sim_country=, 
app_locales=Locales for com.facebook.katana for user 10 are [en_US] 
"""


def test_privacy_state_reads_a_locked_down_phone():
    assert adb_client.parse_privacy_state(PRIVACY_OK, "en-US") == {
        "location_off": True, "facebook_location_blocked": True, "scanning_off": True, "mobile_data_off": True,
        "sim_present": False, "sim_country": None, "language": "en-US"}


def test_privacy_state_notices_location_a_sim_and_another_language():
    out = (PRIVACY_OK.replace("location=false", "location=true")
           .replace("FINE_LOCATION: ignore", "FINE_LOCATION: allow")
           .replace("sim_state=ABSENT,ABSENT", "sim_state=LOADED,ABSENT").replace("sim_country=,", "sim_country=kh,")
           .replace("[en_US]", "[km_KH]").replace("mobile_data=0", "mobile_data=1"))
    state = adb_client.parse_privacy_state(out, "en-US")
    assert state["location_off"] is False and state["facebook_location_blocked"] is False
    assert state["sim_present"] is True and state["sim_country"] == "KH"
    assert state["language"] is None and state["mobile_data_off"] is False


def test_privacy_state_without_answers_is_unknown_not_safe():
    state = adb_client.parse_privacy_state("", "en-US")
    assert state["location_off"] is None and state["facebook_location_blocked"] is None


def test_apply_privacy_refuses_odd_input():
    client = adb_client.AdbClient.__new__(adb_client.AdbClient)
    with pytest.raises(ValueError):
        client.apply_privacy("PIXEL", 10, language="en-US; reboot")


def test_a_silent_failure_names_the_command_and_exit_code(monkeypatch):
    class Done:
        returncode, stdout, stderr = 137, "", ""

    monkeypatch.setattr(adb_client.subprocess, "run", lambda *a, **k: Done())
    client = adb_client.AdbClient(binary="adb")
    with pytest.raises(adb_client.AdbError) as error:
        client._execute(["-s", "SERIAL1", "shell", "uiautomator", "dump", "/sdcard/x.xml"])
    assert str(error.value) == "ADB failed with exit code 137: shell uiautomator dump /sdcard/x.xml"
    Done.stderr = "Killed"
    with pytest.raises(adb_client.AdbError, match=r"^Killed \(shell uiautomator dump"):
        client._execute(["-s", "SERIAL1", "shell", "uiautomator", "dump", "/sdcard/x.xml"])


def _fake_adb(tmp_path, body):
    """An `adb` that runs `body` as a shell script with the streamed file on its stdin."""
    script = tmp_path / "adb"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    client = adb_client.AdbClient(binary=str(script))
    client._transports, client._transports_at = {}, float("inf")  # listed, and never listed again
    return client


def test_write_content_streams_the_whole_file(tmp_path):
    received = tmp_path / "received"
    client = _fake_adb(tmp_path, f"cat > {received}")
    local = tmp_path / "photo.jpg"
    local.write_bytes(b"jpeg bytes")
    assert client.write_content("PIXEL", 11, "content://x/media?name=a.jpg", str(local)) is True
    assert received.read_bytes() == b"jpeg bytes"


def test_write_content_stops_once_the_receiver_gave_up(tmp_path):
    """The companion app stops reading when the gallery refuses a file; the write must not hang."""
    import time
    client = _fake_adb(tmp_path, "exec sleep 30")
    local = tmp_path / "photo.jpg"
    local.write_bytes(b"jpeg bytes")
    asked = []
    started = time.monotonic()
    assert client.write_content("PIXEL", 11, "content://x/media?name=a.jpg", str(local), timeout=20,
                                stop_when=lambda: asked.append(1) or len(asked) >= 2, check_every_s=0.05) is False
    assert time.monotonic() - started < 5 and len(asked) == 2


def test_write_content_times_out_and_reports_errors(tmp_path):
    local = tmp_path / "photo.jpg"
    local.write_bytes(b"jpeg bytes")
    with pytest.raises(adb_client.AdbError, match="timed out"):
        _fake_adb(tmp_path, "exec sleep 30").write_content("PIXEL", 11, "content://x", str(local), timeout=0.3,
                                                           check_every_s=0.05)
    with pytest.raises(adb_client.AdbError, match="Error while accessing provider"):
        _fake_adb(tmp_path, "echo 'Error while accessing provider' >&2; exit 1").write_content(
            "PIXEL", 11, "content://x", str(local))


DUPLICATE_LISTING = """List of devices attached
28251FDH300HW2         offline usb:3-2.2.7.2 transport_id:12
28251FDH300HW2         device usb:3-2.2.7.2 product:cheetah model:Pixel_7_Pro device:cheetah transport_id:329
"""


def _recording_client(monkeypatch, answer):
    """A client whose adb answers through `answer(args)` and remembers every call."""
    calls = []
    monkeypatch.setattr(adb_client, "canonical_serial", lambda serial: serial)
    client = adb_client.AdbClient(binary="adb")

    def execute(args, timeout=None):
        calls.append(args)
        return answer(args)
    client._execute = execute
    return client, calls


def test_a_serial_adb_lists_twice_is_reached_by_its_live_connection_id(monkeypatch):
    def answer(args):
        if args == ["devices", "-l"]:
            return DUPLICATE_LISTING
        if args[:2] == ["-s", "28251FDH300HW2"]:
            raise adb_client.AdbError("adb: more than one device with serial 28251FDH300HW2")
        return "28251FDH300HW2" if args[-1] == "ro.serialno" else "users"
    client, calls = _recording_client(monkeypatch, answer)
    [phone] = client.devices()
    assert phone["serial"] == "28251FDH300HW2" and phone["state"] == "device" and "target" not in phone and "transport_id" not in phone
    assert client.shell("28251FDH300HW2", "pm", "list", "users") == "users"
    assert calls[-1] == ["-t", "329", "shell", "pm", "list", "users"]


def test_a_duplicate_that_appears_after_listing_is_retried_once_on_the_live_connection(monkeypatch):
    listings = iter(["List of devices attached\n28251FDH300HW2 device usb:3-2 transport_id:7\n", DUPLICATE_LISTING])

    def answer(args):
        if args == ["devices", "-l"]:
            return next(listings)
        if args[-1] == "ro.serialno":
            return "28251FDH300HW2"
        if args[:2] == ["-s", "28251FDH300HW2"]:
            raise adb_client.AdbError("adb: more than one device with serial 28251FDH300HW2 (shell pm list users)")
        return "users"
    client, calls = _recording_client(monkeypatch, answer)
    client.devices()
    assert client.shell("28251FDH300HW2", "pm", "list", "users") == "users"
    assert calls[-1] == ["-t", "329", "shell", "pm", "list", "users"]


def test_other_adb_failures_are_not_retried(monkeypatch):
    def answer(args):
        if args == ["devices", "-l"]:
            return "List of devices attached\nPIXEL device usb:1 transport_id:3\n"
        if args[-1] == "ro.serialno":
            return "PIXEL"
        raise adb_client.AdbError("Killed (shell pm list users)")
    client, calls = _recording_client(monkeypatch, answer)
    client.devices()
    with pytest.raises(adb_client.AdbError, match="Killed"):
        client.shell("PIXEL", "pm", "list", "users")
    assert sum(args[-3:] == ["pm", "list", "users"] for args in calls) == 1


TWO_PHONES = """List of devices attached
PIXELA device usb:1 transport_id:3
PIXELB device usb:2 transport_id:4
"""


def _two_phone_answer(args):
    if args == ["devices", "-l"]:
        return TWO_PHONES
    if args[-1] == "ro.serialno":
        return args[1]
    return "ok"


def test_commands_reuse_the_phone_list_instead_of_listing_every_phone_each_time(monkeypatch):
    client, calls = _recording_client(monkeypatch, _two_phone_answer)
    for _ in range(5):
        client.shell("PIXELA", "id")
        client.shell("PIXELB", "id")
    assert sum(args == ["devices", "-l"] for args in calls) == 1
    assert sum(args[-1] == "ro.serialno" for args in calls) == 2


def test_the_phone_list_is_read_again_once_it_is_old(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(adb_client.time, "monotonic", lambda: clock[0])
    client, calls = _recording_client(monkeypatch, _two_phone_answer)
    client.shell("PIXELA", "id")
    clock[0] += adb_client.TRANSPORTS_MAX_AGE_S + 1
    client.shell("PIXELA", "id")
    assert sum(args == ["devices", "-l"] for args in calls) == 2


def test_a_phone_missing_from_the_list_is_looked_for_again_but_not_on_every_command(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(adb_client.time, "monotonic", lambda: clock[0])
    client, calls = _recording_client(monkeypatch, _two_phone_answer)
    client.shell("PIXELA", "id")
    client.shell("NEWPHONE", "id")  # just listed: no second listing yet
    assert sum(args == ["devices", "-l"] for args in calls) == 1
    clock[0] += adb_client.UNKNOWN_SERIAL_RELIST_S + 1
    client.shell("NEWPHONE", "id")
    assert sum(args == ["devices", "-l"] for args in calls) == 2
    assert calls[-1] == ["-s", "NEWPHONE", "shell", "id"]


def test_grant_media_grants_the_reel_pickers_permission_too(monkeypatch):
    sent = []
    client = adb_client.AdbClient(binary="adb")
    monkeypatch.setattr(client, "shell", lambda serial, *command, timeout=None: sent.append(command) or "")
    client.grant_media("PIXEL", 16)
    [(script,)] = sent
    for permission in ("READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO", "READ_MEDIA_VISUAL_USER_SELECTED"):
        assert f"pm grant --user 16 com.facebook.katana android.permission.{permission} " in script
    assert script.endswith("; true")  # a permission older Android lacks does not fail the rest


def _parcel_dump(words: list[int]) -> str:
    """`service call` output for these 32-bit words, in its hex dump layout."""
    lines = []
    for offset in range(0, len(words), 4):
        row = " ".join(f"{word & 0xFFFFFFFF:08x}" for word in words[offset:offset + 4])
        lines.append(f"0x{offset * 4:08x}: {row} '................'")
    return "Result: Parcel(\n" + "\n".join(lines) + ")"


def _utf8_words(text: str) -> list[int]:
    data = text.encode("utf-8") + b"\0"
    data += b"\0" * (-len(data) % 4)
    return [len(text.encode("utf-8"))] + [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]


def _utf16_words(text: str) -> list[int]:
    data = text.encode("utf-16-le") + b"\0\0"
    data += b"\0" * (-len(data) % 4)
    return [len(text)] + [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]


def _clip_reply(text: str, label: str | None = None) -> str:
    """A getPrimaryClip reply laid out as a Pixel on Android 17 sends it."""
    label_words = [1] + (_utf8_words(label) if label else [-1])
    description = label_words + [1] + _utf16_words("text/plain") + [-1, 0x7DE2EF84, 0x1A2, 0, 3, 0]
    return _parcel_dump([0, 1] + description + [0, 1, 1] + _utf8_words(text) + [-1, 0, 0, 0, 0])


def test_clipboard_reply_gives_the_first_items_text():
    assert adb_client.parse_clipboard_reply(_clip_reply("https://example.com/share/abc/")) == "https://example.com/share/abc/"
    assert adb_client.parse_clipboard_reply(_clip_reply("héllo 👋\nline two", label="text")) == "héllo 👋\nline two"
    # One character next to counts that look like one-byte strings.
    assert adb_client.parse_clipboard_reply(_clip_reply("*")) == "*"


def test_clipboard_reply_without_a_clip_or_from_a_refusal():
    assert adb_client.parse_clipboard_reply("Result: Parcel(00000000 00000000   '........')") is None
    with pytest.raises(ValueError):
        adb_client.parse_clipboard_reply("Result: Parcel(ffffffec 00000000   '........')")
    with pytest.raises(ValueError):
        adb_client.parse_clipboard_reply("service: Service clipboard does not exist")


def test_clipboard_text_asks_for_the_users_own_clipboard(monkeypatch):
    calls = []
    client = adb_client.AdbClient(binary="adb")
    monkeypatch.setattr(client, "shell", lambda serial, *command, **kwargs: calls.append(command) or _clip_reply("hi"))
    assert client.clipboard_text("PHONE", 12) == "hi"
    assert calls == [("service", "call", "clipboard", "4", "s16", "com.android.shell", "i32", "-1", "i32", "12", "i32", "0")]


def test_foreground_clipboard_gives_the_user_on_screen_and_its_text():
    assert adb_client.parse_foreground_clipboard("user=12\n" + _clip_reply("hello")) == (12, "hello")
    assert adb_client.parse_foreground_clipboard("user=12\nResult: Parcel(00000000 00000000   '........')") == (12, None)
    assert adb_client.parse_foreground_clipboard("rooted\n") is None
    with pytest.raises(ValueError):
        adb_client.parse_foreground_clipboard(_clip_reply("hello"))
    assert 'service call clipboard 4 s16 com.android.shell i32 -1 i32 "$u" i32 0' in adb_client.FOREGROUND_CLIPBOARD_COMMAND


def test_canonical_serial_resolves_aliases_through_device_store(monkeypatch):
    from backend.services import android_devices

    monkeypatch.setattr(android_devices, "load_store", lambda: {"devices": {
        "R58M12345ABC": {"serial": "R58M12345ABC", "aliases": ["R58M12345ABC", "192.168.1.40:5555"]}}})
    assert adb_client.canonical_serial("192.168.1.40:5555") == "R58M12345ABC"
    assert adb_client.canonical_serial("unknown") == "unknown"
