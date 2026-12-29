import json
from unittest.mock import Mock, call

import pytest
from fastapi import HTTPException

from backend.models.profile import ProfileUpdateRequest
from backend.routers import devices, profiles
from backend.services import adb_client, android_devices, android_network, android_ownership, docker_service, proxy_service
from backend.services.adb_client import AdbError, AndroidUser


DEVICES_OUTPUT = """List of devices attached
R58M12345ABC           device usb:1-1.2 product:beyond1 model:SM_G973F device:beyond1 transport_id:3
192.168.1.40:5555      device product:oriole model:Pixel_6 device:oriole transport_id:4
0123456789ABCDEF       unauthorized usb:1-1.3 transport_id:5

"""

USERS_OUTPUT = """Users:
\tUserInfo{0:Owner:c13} running
\tUserInfo{10:FB Page: News:410} running
\tUserInfo{11:Second:410}
"""

DUMPSYS_USER = """Users:
  UserInfo{0:Owner:c13} serialNo=0 isPrimary=true
  UserInfo{10:FB Page: News:410} serialNo=12
  UserInfo{11:Second:410} serialNo=13
"""


def test_parse_devices_reads_state_connection_and_model():
    parsed = adb_client.parse_devices(DEVICES_OUTPUT)
    assert parsed == [
        {"serial": "R58M12345ABC", "state": "device", "connection": "usb", "model": "SM G973F", "transport_id": "3"},
        {"serial": "192.168.1.40:5555", "state": "device", "connection": "wifi", "model": "Pixel 6", "transport_id": "4"},
        {"serial": "0123456789ABCDEF", "state": "unauthorized", "connection": "usb", "model": None, "transport_id": "5"},
    ]


def test_parse_users_keeps_colons_in_names_and_running_state():
    assert adb_client.parse_users(USERS_OUTPUT) == [
        AndroidUser(0, "Owner", 0xC13, True),
        AndroidUser(10, "FB Page: News", 0x410, True),
        AndroidUser(11, "Second", 0x410, False),
    ]
    assert adb_client.parse_user_serials(DUMPSYS_USER) == {0: 0, 10: 12, 11: 13}


def test_parse_health_outputs():
    battery = adb_client.parse_battery("Current Battery Service state:\n  AC powered: false\n  USB powered: true\n  level: 87\n  temperature: 315\n")
    assert battery == {"level": 87, "temperature_c": 31.5, "charging": True}
    df = "Filesystem      1K-blocks    Used Available Use% Mounted on\n/dev/block/dm-5 115823616 40000000 75823616  35% /data\n"
    assert adb_client.parse_free_storage_mb(df) == 74046
    assert adb_client.parse_version_name("    versionCode=1 minSdk=28\n    versionName=450.0.0.40.109\n") == "450.0.0.40.109"
    assert adb_client.parse_package_installed("package:com.facebook.katana\npackage:com.facebook.orca\n", "com.facebook.katana")
    assert not adb_client.parse_package_installed("package:com.facebook.katana.lite\n", "com.facebook.katana")
    assert adb_client.parse_int("Maximum supported users: 4") == 4


def test_parsers_accept_pixel_android_17_output():
    # Recorded from a Pixel 10 Pro XL on Android 17 (SDK 37).
    assert adb_client.parse_devices(
        "List of devices attached\n57231FDCQ009EZ         device usb:3-1 product:mustang model:Pixel_10_Pro_XL device:mustang transport_id:1\n"
    ) == [{"serial": "57231FDCQ009EZ", "state": "device", "connection": "usb", "model": "Pixel 10 Pro XL", "transport_id": "1"}]
    assert adb_client.parse_users("Users:\n\tUserInfo{0:Owner:4c13} running\n\tUserInfo{11:1:410}\n") == [
        AndroidUser(0, "Owner", 0x4C13, True), AndroidUser(11, "1", 0x410, False)]
    assert adb_client.parse_user_serials(
        "  UserInfo{0:null:4c13} serialNo=0 isPrimary=true\n  UserInfo{11:1:410} serialNo=11 isPrimary=false\n"
    ) == {0: 0, 11: 11}
    assert adb_client.parse_int("Maximum supported switchable users: 4") == 4
    battery = adb_client.parse_battery(
        "Current Battery Service state:\n  AC powered: false\n  USB powered: true\n"
        " Time when the latest updated value of the voltage was sent via battery changed broadcast: +1d5h36m6s276ms\n"
        "  level: 56\n  scale: 100\n  temperature: 324\n  Charging state: 1\n")
    assert battery == {"level": 56, "temperature_c": 32.4, "charging": True}
    assert adb_client.parse_free_storage_mb(
        "Filesystem       1K-blocks     Used Available Use% Mounted on\n"
        "/dev/block/dm-67 239543380 77177400 162234908  33% /data/user/0\n") == 158432
    assert adb_client.parse_total_storage_mb(
        "Filesystem       1K-blocks     Used Available Use% Mounted on\n"
        "/dev/block/dm-67 239543380 75635448 163776860  32% /data/user/0\n") == 233929
    assert adb_client.parse_memory("MemTotal:       15948992 kB\nMemFree:  451000 kB\nMemAvailable:    2330852 kB\n") == {
        "used_mb": 13299, "total_mb": 15575}
    assert adb_client.parse_cpu_percent(
        "Tasks: 912 total,   2 running, 910 sleeping,   0 stopped,   0 zombie\n"
        "  Mem:    15575M total,    15133M used,      441M free,        1M buffers\n"
        "800%cpu  44%user   3%nice 119%sys 622%idle   0%iow   8%irq   3%sirq   0%host\n") == 22
    assert adb_client.parse_cpu_percent("no summary") is None
    assert adb_client.parse_timezone_state("Asia/Phnom_Penh\ntrue\n") == {"zone": "Asia/Phnom_Penh", "auto": True}
    assert adb_client.parse_timezone_state("UTC\nfalse\n") == {"zone": "UTC", "auto": False}
    assert adb_client.parse_timezone_state("") == {"zone": None, "auto": None}
    assert [adb_client.parse_switch_flag(value) for value in ("1\n", "0", "null")] == [True, False, None]


@pytest.mark.parametrize("serial", ["", "a b", "x;rm -rf /", "a" * 65])
def test_serial_is_validated(serial):
    with pytest.raises(ValueError):
        adb_client.validate_serial(serial)


def test_parse_screen_and_lock_screen_state():
    assert adb_client.parse_screen_awake("POWER MANAGER (dumpsys power)\n  mWakefulness=Awake\n  mWakefulnessChanging=false\n") is True
    assert adb_client.parse_screen_awake("  mWakefulness=Asleep\n") is False
    assert adb_client.parse_screen_awake("  mWakefulness=Dozing\n") is False
    assert adb_client.parse_screen_awake("Display Power: state=ON\n") is True
    assert adb_client.parse_screen_awake("nothing useful") is None
    assert adb_client.parse_lock_screen_showing("  mKeyguardShowing=true\n") is True
    # The KeyguardController value wins over window policy flags.
    assert adb_client.parse_lock_screen_showing("  mKeyguardShowing=false\n    mDreamingLockscreen=true\n") is False
    assert adb_client.parse_lock_screen_showing("    mShowingLockscreen=false mShowingDream=false mDreamingLockscreen=true\n") is True
    assert adb_client.parse_lock_screen_showing("") is None
    # Recorded from a Pixel 10 Pro XL on Android 17.
    assert adb_client.parse_screen_awake(
        "  mWakefulness=Awake\n  mWakefulnessChanging=false\n"
        "Display Power: com.android.server.power.PowerManagerService$2@906ff57\nmWakefulness=1\n") is True
    assert adb_client.parse_screen_awake("mWakefulness=1\n  mWakefulness=Asleep\n") is False
    assert adb_client.parse_screen_awake("mWakefulness=0\n") is False
    assert adb_client.parse_lock_screen_showing(
        "    isKeyguardShowing=false\n  KeyguardController:\n    mKeyguardShowing=false\n    mKeyguardGoingAway=false\n"
        "   KeyguardShowing=false AodShowing=false KeyguardGoingAway=false at display=0\n") is False
    assert adb_client.parse_lock_screen_showing("    isKeyguardShowing=true\n") is True


class FakeAdb:
    """A phone that, like the Pixel, comes up asleep and locked after a switch."""

    def __init__(self):
        self.switched = []
        self.current = 10
        self.awake = True
        self.locked = False
        self.secure_lock = False
        self.starting = None
        self.woken = 0
        self.dismissed = 0
        self.users_list = adb_client.parse_users(USERS_OUTPUT)
        self.serials = adb_client.parse_user_serials(DUMPSYS_USER)
        self.settings = {}
        self.focus = "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"
        self.shell_calls = []

    def setting(self, serial, namespace, key, user_id=None):
        return self.settings.get((user_id, namespace, key))

    def put_setting(self, serial, namespace, key, value, user_id=None):
        self.settings[(user_id, namespace, key)] = value

    def focused_window(self, serial):
        return self.focus

    def shell(self, *args):
        self.shell_calls.append(args)
        return ""

    def devices(self):
        return adb_client.parse_devices(DEVICES_OUTPUT)

    def properties(self, serial):
        return {"manufacturer": "samsung", "model": "SM-G973F", "android_version": "12", "sdk": 31}

    def users(self, serial):
        if self.starting is not None:
            # The switched-to user reports running one poll after the switch.
            self.users_list = [AndroidUser(u.user_id, u.name, u.flags, u.running or u.user_id == self.starting)
                               for u in self.users_list]
            self.starting = None
        return self.users_list

    def user_serials(self, serial):
        return self.serials

    def current_user(self, serial):
        return self.current

    def max_users(self, serial):
        return 4

    def package_installed(self, serial, user_id, package=adb_client.FACEBOOK_PACKAGE):
        # No companion app: these users were not set up by a PC.
        return user_id != 11 and package == adb_client.FACEBOOK_PACKAGE

    def installed_users(self, serial, package):
        return {user.user_id for user in self.users_list if self.package_installed(serial, user.user_id, package)}

    def read_file(self, serial, path):
        return None

    def package_version(self, serial, package=adb_client.FACEBOOK_PACKAGE):
        return "450.0.0.40.109"

    def battery(self, serial):
        return {"level": 80, "temperature_c": 30.0, "charging": True}

    def free_storage_mb(self, serial):
        return 2048

    def total_storage_mb(self, serial):
        return 65536

    zone = "Asia/Bangkok"
    auto_zone = True

    def timezone_state(self, serial):
        return {"zone": self.zone, "auto": self.auto_zone}

    def set_timezone(self, serial, zone):
        self.zone, self.auto_zone = zone, False

    switcher = True

    def root_signs(self, serial):
        return {"rooted": False, "reasons": []}

    def root_available(self, serial):
        return True

    def user_switcher_enabled(self, serial):
        return self.switcher

    def set_user_switcher(self, serial, enabled):
        self.switcher = enabled

    def cpu_percent(self, serial):
        return 22

    def memory(self, serial):
        return {"used_mb": 13300, "total_mb": 15575}

    stopped = ()

    def stop_user(self, serial, user_id):
        self.stopped = (*self.stopped, user_id)
        self.users_list = [AndroidUser(u.user_id, u.name, u.flags, u.running and u.user_id != user_id)
                           for u in self.users_list]

    def switch_user(self, serial, user_id):
        self.switched.append(user_id)
        self.current = user_id
        self.starting = user_id
        self.awake = False
        self.locked = True

    def screen_awake(self, serial):
        return self.awake

    def lock_screen_showing(self, serial):
        return self.locked

    def wake_screen(self, serial):
        self.woken += 1
        self.awake = True

    def dismiss_lock_screen(self, serial):
        self.dismissed += 1
        if not self.secure_lock:
            self.locked = False


@pytest.fixture
def phone(tmp_path, monkeypatch):
    fake = FakeAdb()
    root = tmp_path / "profiles"
    root.mkdir()
    monkeypatch.setattr(android_devices, "_client", lambda: fake)
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    monkeypatch.setattr(android_devices, "PROFILES_DIR", root)
    monkeypatch.setattr(profiles, "PROFILES_DIR", root)
    monkeypatch.setattr(android_devices, "SWITCH_POLL_S", 0)
    monkeypatch.setattr(android_devices.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(android_devices, "_health_cache", {})
    return fake


def test_phone_list_reads_each_phone_once_then_only_the_opened_one(phone, monkeypatch):
    serial, other = "R58M12345ABC", "192.168.1.40:5555"
    reads = []
    battery = phone.battery
    monkeypatch.setattr(phone, "battery", lambda device: reads.append(device) or battery(device))
    android_devices.list_devices()
    assert sorted(reads) == sorted([serial, other])
    # The 20 s background poll asks nothing of the phones once each has been read.
    phone.current = 11
    listed = android_devices.list_devices()
    assert len(reads) == 2
    assert next(d for d in listed["devices"] if d["serial"] == serial)["health"]["current_user"] == 10
    # A scan already reads the user on screen and keeps the remembered read in step.
    android_devices.scan_device(serial)
    listed = android_devices.list_devices()
    assert next(d for d in listed["devices"] if d["serial"] == serial)["health"]["current_user"] == 11
    # So does a switch, with one quick read instead of the whole health read.
    devices.switch_user(serial, devices.SwitchUserRequest(user_id=10))
    listed = android_devices.list_devices()
    assert next(d for d in listed["devices"] if d["serial"] == serial)["health"]["current_user"] == 10
    assert len(reads) == 2
    # Opening a phone on the Devices screen reads that phone, and only it.
    opened = devices.read_device_health(serial)
    assert opened["serial"] == serial and opened["health"]["battery"]["level"] == 80
    assert reads[2:] == [serial]


def test_list_devices_registers_authorized_phones_with_health(phone):
    result = android_devices.list_devices()
    assert result["adb_available"] is True
    by_serial = {device["serial"]: device for device in result["devices"]}
    assert set(by_serial) == {"R58M12345ABC", "192.168.1.40:5555", "0123456789ABCDEF"}
    assert by_serial["R58M12345ABC"]["health"]["battery"]["level"] == 80
    assert by_serial["R58M12345ABC"]["health"]["cpu_percent"] == 22
    assert by_serial["R58M12345ABC"]["health"]["memory"] == {"used_mb": 13300, "total_mb": 15575}
    # Unauthorized phones are shown but not remembered or queried.
    assert by_serial["0123456789ABCDEF"]["health"] is None
    stored = json.loads(android_devices.DEVICES_FILE.read_text())["devices"]
    assert "0123456789ABCDEF" not in stored


@pytest.mark.parametrize("saved", ["1", "0", None, "denied"])
def test_new_user_skips_only_its_own_welcome_setup_and_verifies_the_flag(phone, monkeypatch, saved):
    serial = "R58M12345ABC"
    writes = []
    monkeypatch.setattr(android_ownership, "ensure_primary", lambda *args: None)

    def create_user(device_serial, name):
        assert (device_serial, name) == (serial, "New account")
        phone.users_list.append(AndroidUser(12, name, 0x410, False))
        phone.serials[12] = 14
        return 12

    def put_setting(*args):
        writes.append(args)
        if saved == "denied":
            raise AdbError("Permission denied")

    def setting(*args):
        assert args == (serial, "secure", "user_setup_complete", 12)
        return saved

    monkeypatch.setattr(phone, "create_user", create_user, raising=False)
    monkeypatch.setattr(phone, "put_setting", put_setting, raising=False)
    monkeypatch.setattr(phone, "setting", setting, raising=False)
    if saved == "1":
        result = android_devices.create_android_user(serial, " New account ")
        assert result["user_id"] == 12
    else:
        with pytest.raises(AdbError, match="user 12 was created.*Use the existing user"):
            android_devices.create_android_user(serial, " New account ")
    assert writes == [(serial, "secure", "user_setup_complete", "1", 12)]
    assert phone.switched == []
    stored = json.loads(android_devices.DEVICES_FILE.read_text())
    assert any(user["user_id"] == 12 for user in stored["devices"][serial]["last_scan"]["users"])


@pytest.mark.parametrize("focus,close", [
    ("com.google.android.setupwizard/.user.UserWarningActivity", True),
    ("com.android.setupwizard/.SetupWizardActivity", True),
    ("com.facebook.katana/.LoginActivity", False),
    (None, False),
])
def test_existing_user_setup_closes_only_a_visible_welcome_wizard(focus, close):
    client = Mock(spec=adb_client.AdbClient)
    client.setting.return_value = "1"
    client.current_user.return_value = 10
    client.focused_window.return_value = focus
    android_devices.complete_android_user_setup(client, "PIXEL", 10)
    client.put_setting.assert_called_once_with("PIXEL", "secure", "user_setup_complete", "1", 10)
    if close:
        assert client.shell.call_args_list == [
            call("PIXEL", "am", "force-stop", "--user", "10", focus.split("/")[0]),
            call("PIXEL", "input", "keyevent", "3"),
        ]
    else:
        client.shell.assert_not_called()


def test_setup_skip_never_changes_owner_or_another_users_screen():
    client = Mock(spec=adb_client.AdbClient)
    with pytest.raises(AdbError, match="owner"):
        android_devices.complete_android_user_setup(client, "PIXEL", 0)
    client.put_setting.assert_not_called()
    client.setting.return_value = "1"
    client.current_user.return_value = 0
    android_devices.complete_android_user_setup(client, "PIXEL", 11)
    client.focused_window.assert_not_called()
    client.shell.assert_not_called()


@pytest.mark.parametrize("foreground", [False, True])
def test_lineage_setup_routes_home_to_quickstep_for_the_secondary_user(foreground):
    client = Mock(spec=adb_client.AdbClient)
    client.setting.return_value = "1"
    client.current_user.return_value = 11 if foreground else 0
    wizard = "org.lineageos.setupwizard"
    client.focused_window.return_value = f"{wizard}/.WelcomeActivity"
    client.package_installed.return_value = True
    launcher = "com.android.launcher3/.uioverrides.QuickstepLauncher"
    home = ("-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME")
    resolve = ("PIXEL", "cmd", "package", "resolve-activity", "--components", "--query-flags", "786432",
               "--user", "11", *home)
    client.shell.side_effect = [f"{wizard}/.SetupWizardActivity\n", f"{launcher}\n", "", f"{launcher}\n", ""]

    android_devices.complete_android_user_setup(client, "PIXEL", 11, prepare_lineage_home=not foreground)

    expected = [call(*resolve), call(*resolve, "-n", launcher),
                call("PIXEL", "pm", "disable-user", "--user", "11", wizard), call(*resolve)]
    if foreground:
        expected.append(call("PIXEL", "am", "start", "--user", "11", *home, "-n", launcher))
    else:
        client.focused_window.assert_not_called()
    assert client.shell.call_args_list == expected
    client.switch_user.assert_not_called()


@pytest.mark.parametrize("launcher_available", [False, True])
def test_lineage_setup_keeps_the_wizard_when_quickstep_cannot_take_over(launcher_available):
    client = Mock(spec=adb_client.AdbClient)
    client.setting.return_value = "1"
    client.current_user.return_value = 0
    client.package_installed.return_value = True
    wizard = "org.lineageos.setupwizard"
    launcher = "com.android.launcher3/.uioverrides.QuickstepLauncher"
    client.shell.side_effect = [f"{wizard}/.SetupWizardActivity",
                                launcher if launcher_available else "No activity found",
                                "", "No activity found", ""]

    with pytest.raises(AdbError, match="Quickstep"):
        android_devices.complete_android_user_setup(client, "PIXEL", 11, prepare_lineage_home=True)

    package_changes = [command for command in client.shell.call_args_list if command.args[1] == "pm"]
    assert package_changes == ([call("PIXEL", "pm", "disable-user", "--user", "11", wizard),
                                call("PIXEL", "pm", "enable", "--user", "11", wizard)] if launcher_available else [])


def test_list_devices_reports_missing_adb(phone, monkeypatch):
    class Missing(FakeAdb):
        def devices(self):
            raise adb_client.AdbUnavailable("ADB is not installed.")
    monkeypatch.setattr(android_devices, "_client", lambda: Missing())
    result = android_devices.list_devices()
    assert result == {"adb_available": False, "adb_error": "ADB is not installed.", "devices": []}


def test_rescan_reads_root_again_after_rooted_debugging_is_turned_off(phone, monkeypatch):
    serial = "R58M12345ABC"
    monkeypatch.setattr(phone, "root_signs", lambda device: {"rooted": True, "reasons": ["rooted debugging"]})
    android_devices.list_devices()
    health = lambda: next(d for d in android_devices.list_devices()["devices"] if d["serial"] == serial)["health"]
    assert health()["root"]["rooted"] is True
    # Turned off by hand: the list keeps its remembered read, a rescan reads root again.
    monkeypatch.setattr(phone, "root_signs", lambda device: {"rooted": False, "reasons": []})
    assert health()["root"]["rooted"] is True
    android_devices.scan_device(serial)
    assert health()["root"] == {"rooted": False, "reasons": []}


def test_scan_lists_users_and_import_creates_disabled_android_profile(phone):
    device = android_devices.scan_device("R58M12345ABC")
    users = {row["user_id"]: row for row in device["last_scan"]["users"]}
    assert users[0]["control_user"] is True
    assert users[10]["current"] is True and users[10]["facebook_installed"] is True
    assert users[11]["facebook_installed"] is False
    assert device["android_version"] == "12"

    profile = android_devices.import_user("R58M12345ABC", 10, "  News page ", "Phones")
    assert profile["name"] == "News page" and profile["group"] == "Phones"
    assert profile["runtime"] == {"kind": "android_user", "device_serial": "R58M12345ABC",
                                  "android_user_id": 10, "android_user_serial": 12,
                                  "android_user_name": "FB Page: News"}
    assert profile["automation"]["enabled"] is False
    assert profile["network"]["mode"] == "direct"
    assert android_devices.is_android_profile(profile["id"])

    rescan = android_devices.scan_device("R58M12345ABC")
    linked = {row["user_id"]: row["profile_id"] for row in rescan["last_scan"]["users"]}
    assert linked[10] == profile["id"] and linked[11] is None
    assert android_devices.list_devices()["devices"][0]["profile_count"] == 1

    with pytest.raises(ValueError, match="already linked"):
        android_devices.import_user("R58M12345ABC", 10, "Again")


def test_recreated_user_with_reused_id_is_not_linked_to_old_profile(phone):
    android_devices.scan_device("R58M12345ABC")
    old = android_devices.import_user("R58M12345ABC", 10, "Old")
    phone.serials = {**phone.serials, 10: 99}
    rescan = android_devices.scan_device("R58M12345ABC")
    row = next(row for row in rescan["last_scan"]["users"] if row["user_id"] == 10)
    assert row["profile_id"] is None
    new = android_devices.import_user("R58M12345ABC", 10, "New")
    assert new["id"] != old["id"]


def test_control_user_and_unscanned_phone_cannot_be_imported(phone):
    with pytest.raises(android_devices.DeviceNotFound):
        android_devices.import_user("R58M12345ABC", 10, "Before scan")
    android_devices.scan_device("R58M12345ABC")
    with pytest.raises(ValueError, match="control user"):
        android_devices.import_user("R58M12345ABC", 0, "Owner")
    with pytest.raises(android_devices.DeviceNotFound):
        android_devices.import_user("R58M12345ABC", 42, "Missing")


def test_scan_rejects_unauthorized_and_disconnected_phones(phone):
    with pytest.raises(HTTPException) as error:
        devices.scan_device("0123456789ABCDEF")
    assert error.value.status_code == 409 and "Allow USB debugging" in error.value.detail
    with pytest.raises(HTTPException) as error:
        devices.scan_device("NOTCONNECTED")
    assert error.value.status_code == 404


def test_phone_with_accounts_cannot_be_forgotten(phone):
    android_devices.scan_device("R58M12345ABC")
    android_devices.import_user("R58M12345ABC", 10, "Account")
    with pytest.raises(ValueError, match="accounts"):
        android_devices.forget_device("R58M12345ABC")
    android_devices.list_devices()
    android_devices.forget_device("192.168.1.40:5555")
    assert "192.168.1.40:5555" not in android_devices.load_store()["devices"]


def test_switch_user_waits_until_user_is_running_awake_and_unlocked(phone):
    result = devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=11))
    assert result == {"current_user": 11, "running": True, "screen_awake": True,
                      "lock_screen_showing": False, "ready": True, "reason": None,
                      "stopped_user": 10, "stop_error": None}
    assert phone.switched == [11]
    assert (phone.woken, phone.dismissed) == (1, 1)
    assert phone.settings[(11, "secure", "user_setup_complete")] == "1"
    with pytest.raises(HTTPException) as error:
        devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=42))
    assert error.value.status_code == 404


def test_switching_to_the_main_user_stops_the_account_user_it_left(phone):
    assert phone.current == 10
    result = devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=0))
    assert result["ready"] is True and phone.switched == [0]
    assert phone.stopped == (10,) and (result["stopped_user"], result["stop_error"]) == (10, None)


def test_a_user_android_will_not_stop_is_reported_not_hidden(phone, monkeypatch):
    def refuses(serial, user_id):
        raise adb_client.AdbError("Error: can't stop user")
    monkeypatch.setattr(phone, "stop_user", refuses)
    result = devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=0))
    assert result["ready"] is True and result["stopped_user"] is None and "kept running" in result["stop_error"]


def test_every_switch_stops_the_user_it_left_but_never_the_main_user(phone):
    devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=11))  # account to account
    assert phone.stopped == (10,)
    devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=0))  # account to main
    devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=0))  # already on main: nothing left
    assert phone.stopped == (10, 11)
    devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=11))  # main to account
    assert phone.stopped == (10, 11)


def test_installed_users_reads_every_user_from_one_dumpsys():
    output = ("Packages:\n  Package [com.facebook.katana] (abc):\n"
              "    User 0: ceDataInode=1 installed=true hidden=false\n"
              "    User 10: ceDataInode=2 installed=false hidden=false\n"
              "    User 11: ceDataInode=3 installed=true hidden=false\n"
              "  Hidden system packages:\n    User 10: ceDataInode=2 installed=true\n")
    # A user listed twice counts by its first line.
    assert adb_client.parse_installed_users(output) == {0, 11}
    assert adb_client.parse_installed_users("Unable to find package: com.example") == set()
    assert adb_client.parse_installed_users("something else") is None


def test_scan_asks_each_user_when_the_one_call_is_not_understood(phone, monkeypatch):
    monkeypatch.setattr(phone, "installed_users", lambda serial, package: None, raising=False)
    asked = []
    original = phone.package_installed
    monkeypatch.setattr(phone, "package_installed", lambda serial, user_id, package=adb_client.FACEBOOK_PACKAGE:
                        asked.append(user_id) or original(serial, user_id, package), raising=False)
    result = android_devices.scan_device("R58M12345ABC")
    assert {row["user_id"]: row["facebook_installed"] for row in result["last_scan"]["users"]} == {0: True, 10: True, 11: False}
    assert set(asked) == {0, 10, 11}


def _count_agent_reads(monkeypatch):
    reads = []

    def read_user(client, serial, user_id, installed=None):
        reads.append(user_id)
        return {"readable": True, "version": "1", "account": {"name": f"read {len(reads)}"}, "pin_set": False, "proxy": None}
    monkeypatch.setattr(android_ownership, "read_user", read_user)
    return reads


def test_quick_scan_keeps_a_stopped_users_companion_details_without_starting_it(phone, monkeypatch):
    reads = _count_agent_reads(monkeypatch)
    first = android_devices.scan_device("R58M12345ABC")  # user 11 is stopped and never read: it is read once
    assert sorted(reads) == [0, 10, 11] and first["last_scan"]["full_scan_at"] is None
    reads.clear()
    again = android_devices.scan_device("R58M12345ABC")
    assert sorted(reads) == [0, 10]  # only running users are read again
    stopped = next(row for row in again["last_scan"]["users"] if row["user_id"] == 11)
    assert stopped["agent"]["account"]["name"] == "read 3"


def test_full_scan_reads_every_user_and_records_when(phone, monkeypatch):
    reads = _count_agent_reads(monkeypatch)
    android_devices.scan_device("R58M12345ABC")
    reads.clear()
    full = android_devices.scan_device("R58M12345ABC", full=True)
    assert sorted(reads) == [0, 10, 11]
    assert full["last_scan"]["full_scan_at"] == full["last_scan"]["scanned_at"]
    # A later quick scan keeps the time of the last full one.
    assert android_devices.scan_device("R58M12345ABC")["last_scan"]["full_scan_at"] == full["last_scan"]["full_scan_at"]


def test_quick_scan_reads_a_stopped_user_again_when_its_id_was_reused(phone, monkeypatch):
    reads = _count_agent_reads(monkeypatch)
    android_devices.scan_device("R58M12345ABC")
    reads.clear()
    phone.serials = {**phone.serials, 11: 99}  # user 11 was removed and a new one took its ID
    android_devices.scan_device("R58M12345ABC")
    assert 11 in reads


def _companion_in(phone, monkeypatch, *user_ids):
    """The phone reports the companion app in these users (the fake has it nowhere by default)."""
    real = phone.installed_users
    monkeypatch.setattr(phone, "installed_users", lambda serial, package: set(user_ids)
                        if package == android_devices.AGENT_PACKAGE else real(serial, package), raising=False)


def _earlier_read(phone, monkeypatch, zone):
    """A first scan read user 11's companion app while it ran (its account on `zone`); it is stopped now."""
    monkeypatch.setattr(android_ownership, "read_user", lambda client, serial, user_id, installed=None: {
        "readable": True, "account": {"name": "Second", "timezone": zone}, "pin_set": False, "proxy": None})
    stopped = phone.users_list
    phone.users_list = [AndroidUser(u.user_id, u.name, u.flags, True) for u in stopped]
    android_devices.scan_device("R58M12345ABC")
    phone.users_list = stopped


def test_full_scan_starts_a_stopped_user_on_the_phones_time_zone(phone, monkeypatch):
    _companion_in(phone, monkeypatch, 10, 11)
    _earlier_read(phone, monkeypatch, phone.zone)
    reads = _count_agent_reads(monkeypatch)
    result = android_devices.scan_device("R58M12345ABC", full=True)
    assert 11 in reads
    assert next(row for row in result["last_scan"]["users"] if row["user_id"] == 11)["agent_note"] is None


def test_full_scan_never_starts_a_user_whose_account_is_on_another_time_zone(phone, monkeypatch):
    _companion_in(phone, monkeypatch, 10, 11)
    _earlier_read(phone, monkeypatch, "America/Denver")
    reads = _count_agent_reads(monkeypatch)
    result = android_devices.scan_device("R58M12345ABC", full=True)
    assert 11 not in reads
    row = next(row for row in result["last_scan"]["users"] if row["user_id"] == 11)
    assert "America/Denver" in row["agent_note"] and phone.zone in row["agent_note"]
    assert row["agent"]["account"]["name"] == "Second"  # its last reading stays shown


def test_a_never_read_user_with_an_unknown_time_zone_is_not_started(phone, monkeypatch):
    _companion_in(phone, monkeypatch, 11)
    reads = _count_agent_reads(monkeypatch)
    result = android_devices.scan_device("R58M12345ABC")
    assert 11 not in reads
    assert "isn't known" in next(row for row in result["last_scan"]["users"] if row["user_id"] == 11)["agent_note"]


def test_quick_scan_starts_no_user_while_a_job_holds_the_phone(phone, monkeypatch):
    _companion_in(phone, monkeypatch, 11)
    _earlier_read(phone, monkeypatch, phone.zone)
    phone.serials = {**phone.serials, 11: 99}  # would need a fresh read
    reads = _count_agent_reads(monkeypatch)
    assert android_devices.hold_for_job("R58M12345ABC", "job")
    try:
        result = android_devices.scan_device("R58M12345ABC")
        with pytest.raises(AdbError, match="running a queued job"):
            android_devices.scan_device("R58M12345ABC", full=True)
    finally:
        android_devices.release_job("R58M12345ABC")
    assert 11 not in reads
    assert "queued post" in next(row for row in result["last_scan"]["users"] if row["user_id"] == 11)["agent_note"]


def test_switching_to_the_user_already_on_screen_sends_no_switch(phone):
    phone.current = 10
    phone.users_list = [AndroidUser(u.user_id, u.name, u.flags, u.running or u.user_id == 10) for u in phone.users_list]
    result = android_devices.switch_user("R58M12345ABC", 10)
    assert result["ready"] is True
    assert phone.switched == []


def test_viewing_the_user_on_screen_skips_the_switch_and_wakes_the_screen(phone):
    phone.current = 10
    phone.users_list = [AndroidUser(u.user_id, u.name, u.flags, u.running or u.user_id == 10) for u in phone.users_list]
    phone.awake = False
    assert android_devices.show_if_on_screen("R58M12345ABC", 10) is True
    assert phone.switched == [] and phone.woken == 1
    # Another user still needs the switch (and its checks).
    assert android_devices.show_if_on_screen("R58M12345ABC", 11) is False


def test_viewing_the_user_on_screen_is_refused_while_a_job_holds_the_phone(phone):
    phone.current = 10
    assert android_devices.hold_for_job("R58M12345ABC", "job")
    try:
        with pytest.raises(android_devices.PhoneBusy, match="running a queued job"):
            android_devices.show_if_on_screen("R58M12345ABC", 10)
    finally:
        android_devices.release_job("R58M12345ABC")


def test_opening_a_users_screen_clears_its_existing_welcome_wizard(phone):
    phone.focus = "com.google.android.setupwizard/.user.UserWarningActivity"
    result = android_devices.switch_user("R58M12345ABC", 11)
    assert result["ready"] is True
    assert phone.shell_calls == [
        ("R58M12345ABC", "am", "force-stop", "--user", "11", "com.google.android.setupwizard"),
        ("R58M12345ABC", "input", "keyevent", "3"),
    ]


def test_opening_owner_screen_leaves_its_setup_untouched(phone):
    result = android_devices.switch_user("R58M12345ABC", 0)
    assert result["ready"] is True
    assert phone.settings == {}
    assert phone.shell_calls == []


def test_manager_switch_uses_account_opening_for_a_linked_user(phone, monkeypatch):
    android_devices.scan_device("R58M12345ABC")
    profile = android_devices.import_user("R58M12345ABC", 11, "Account")
    opened = {"switch": {"current_user": 11, "ready": True, "reason": None},
              "ready": False, "reason": "Proxy did not verify"}
    safe_open = Mock(return_value=opened)
    monkeypatch.setattr(android_network, "open_account", safe_open)
    result = android_devices.switch_user("R58M12345ABC", 11)
    safe_open.assert_called_once_with(profile["id"])
    assert result["ready"] is False and result["reason"] == "Proxy did not verify"
    assert phone.switched == []


def test_focused_window_ignores_null_focus_from_another_display():
    client = adb_client.AdbClient()
    client.shell = Mock(return_value=("  mCurrentFocus=null\n"
                                    "  mCurrentFocus=Window{123 u11 com.google.android.setupwizard/.user.UserWarningActivity}\n"))
    assert client.focused_window("PIXEL") == "com.google.android.setupwizard/.user.UserWarningActivity"
    assert "-m1" not in client.shell.call_args.args[1]


def test_switch_user_reports_secure_lock_screen_instead_of_claiming_ready(phone, monkeypatch):
    monkeypatch.setattr(android_devices, "SWITCH_READY_TIMEOUT_S", 0.05)
    phone.secure_lock = True
    result = android_devices.switch_user("R58M12345ABC", 11)
    assert result["ready"] is False
    assert result["lock_screen_showing"] is True
    assert "lock screen" in result["reason"]


def test_unreadable_lock_screen_state_is_not_ready(phone, monkeypatch):
    monkeypatch.setattr(android_devices, "SWITCH_READY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(phone, "lock_screen_showing", lambda serial: None)
    result = android_devices.switch_user("R58M12345ABC", 11)
    assert result["ready"] is False
    assert result["reason"] == "Couldn’t read the phone’s lock screen state."


def test_concurrent_switch_on_the_same_phone_is_rejected(phone):
    lock = android_devices._switch_locks.setdefault("R58M12345ABC", android_devices.threading.Lock())
    lock.acquire()
    try:
        with pytest.raises(HTTPException) as error:
            devices.switch_user("R58M12345ABC", devices.SwitchUserRequest(user_id=11))
        assert error.value.status_code == 409
        assert phone.switched == []
    finally:
        lock.release()


def test_android_profiles_never_reach_docker_or_edit_runtime_settings(phone, monkeypatch):
    android_devices.scan_device("R58M12345ABC")
    profile = android_devices.import_user("R58M12345ABC", 10, "Account")

    def fail(*args, **kwargs):
        raise AssertionError("Docker must not be called for Android profiles")
    monkeypatch.setattr(docker_service, "asyncio_subprocess_run", fail)
    import asyncio
    with pytest.raises(ValueError, match="Android phone"):
        asyncio.run(docker_service.run_profile_action(profile["id"], "start"))

    from backend.services import automation_service
    with pytest.raises(ValueError, match="Android phone"):
        asyncio.run(automation_service.run_profile_lifecycle_action(profile["id"], "start"))

    with pytest.raises(HTTPException) as error:
        profiles.update_profile(profile["id"], ProfileUpdateRequest(network={"mode": "direct"}))
    assert error.value.status_code == 400
    renamed = profiles.update_profile(profile["id"], ProfileUpdateRequest(name="Renamed", group="Phones"))
    assert renamed["name"] == "Renamed"
    assert renamed["automation"]["enabled"] is False
    assert renamed["runtime"]["kind"] == "android_user"


def test_import_reserves_one_free_proxy_for_the_phone_account(phone, tmp_path, monkeypatch):
    pool = tmp_path / "proxy_pool.json"
    pool.write_text(json.dumps([{"id": "p1", "host": "10.0.0.1", "port": 1080, "username": "u", "password": "pw",
                                 "type": "socks5", "assigned": False, "profile_id": None}]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)
    android_devices.scan_device("R58M12345ABC")
    profile = android_devices.import_user("R58M12345ABC", 10, "News", proxy_id="p1")
    assert profile["network"]["mode"] == "pool" and profile["network"]["proxy_id"] == "p1"
    # Reserved only: the phone keeps its own network until the companion app is set up.
    assert profile["android_network"] == {"status": "not_set_up"}
    assert json.loads(pool.read_text())[0]["profile_id"] == profile["id"]

    with pytest.raises(ValueError, match="limit per proxy"):
        android_devices.import_user("R58M12345ABC", 11, "Second", proxy_id="p1")
    # The refused import leaves no account behind.
    assert len(android_devices.linked_profiles()) == 1


def test_required_auto_proxy_stops_account_creation_when_pool_runs_out(phone, tmp_path, monkeypatch):
    pool = tmp_path / "proxy_pool.json"
    pool.write_text(json.dumps([{"id": "p1", "host": "10.0.0.1", "port": 1080}]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)
    android_devices.scan_device("R58M12345ABC")

    profile = android_devices.import_user("R58M12345ABC", 10, "News", require_proxy=True)
    assert profile["network"]["proxy_id"] == "p1"

    with pytest.raises(android_devices.PhoneProxyUnavailable, match="No eligible phone proxy has room"):
        android_devices.import_user("R58M12345ABC", 11, "Second", require_proxy=True)

    assert {path.name for path in android_devices.PROFILES_DIR.iterdir()} == {profile["id"]}


def _pool_with_timezones(tmp_path, monkeypatch, zones):
    pool = tmp_path / "proxy_pool.json"
    pool.write_text(json.dumps([{"id": proxy_id, "host": "10.0.0.1", "port": 1080, "type": "socks5",
                                 "assigned": False, "profile_id": None, "timezone": zone}
                                for proxy_id, zone in zones.items()]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)


def test_phone_timezone_is_set_only_when_every_account_matches(phone, tmp_path, monkeypatch):
    _pool_with_timezones(tmp_path, monkeypatch, {"vn": "Asia/Ho_Chi_Minh", "us": "America/New_York"})
    android_devices.scan_device("R58M12345ABC")
    assert android_devices.list_devices()["devices"][0]["health"]["timezone"] == {"zone": "Asia/Bangkok", "auto": True}
    android_devices.import_user("R58M12345ABC", 10, "Vietnam", proxy_id="vn")

    # Phnom Penh shares Vietnam's UTC+7, so it matches; automatic detection is turned off.
    assert android_devices.set_timezone("R58M12345ABC", "Asia/Phnom_Penh") == {"zone": "Asia/Phnom_Penh", "auto": False}

    android_devices.import_user("R58M12345ABC", 11, "New York", proxy_id="us")
    # One account at a time (the default) sets the time per account, so a mixed phone is allowed.
    assert android_devices.list_devices()["devices"][0]["one_account_at_a_time"] is True
    android_devices.set_timezone("R58M12345ABC", "America/New_York")
    android_devices.set_timezone("R58M12345ABC", "Asia/Phnom_Penh")
    # With accounts running side by side, one phone time must fit them all.
    android_devices.update_device_settings("R58M12345ABC", False)
    with pytest.raises(ValueError, match="different time: Vietnam"):
        android_devices.set_timezone("R58M12345ABC", "America/New_York")
    assert phone.zone == "Asia/Phnom_Penh"
    with pytest.raises(ValueError, match="Unknown timezone"):
        android_devices.set_timezone("R58M12345ABC", "Mars/Olympus")


def test_switching_from_the_app_only_hides_the_phones_switcher(phone):
    android_devices.list_devices()
    entry = android_devices.list_devices()["devices"][0]
    assert entry["switch_from_app_only"] is True and entry["health"]["user_switcher"] is True
    android_devices.update_device_settings("R58M12345ABC", app_only=True)
    assert phone.switcher is False
    android_devices.update_device_settings("R58M12345ABC", app_only=False)
    assert phone.switcher is True
    assert android_devices.list_devices()["devices"][0]["switch_from_app_only"] is False


@pytest.mark.parametrize('usb_connected', [True, False])
def test_adb_groups_usb_and_wifi_by_hardware_serial_and_routes_commands(monkeypatch, usb_connected):
    client = adb_client.AdbClient(binary='adb')
    commands = []
    usb, wifi = 'PIXEL123', '192.168.1.40:5555'

    def execute(args, timeout=None):
        commands.append(args)
        if args == ['devices', '-l']:
            return ('List of devices attached\n' +
                    (f'{usb} device usb:1-2 model:Pixel_7_Pro\n' if usb_connected else '') +
                    f'{wifi} device model:Pixel_7_Pro\n')
        if args[-2:] == ['getprop', 'ro.serialno']:
            return usb + '\n'
        return '0\n'

    monkeypatch.setattr(client, '_execute', execute)
    devices_list = client.devices()
    assert len(devices_list) == 1
    assert devices_list[0]['serial'] == usb
    assert devices_list[0]['connection'] == ('usb' if usb_connected else 'wifi')
    assert wifi in devices_list[0]['aliases']
    client.current_user(usb)
    assert commands[-1] == ['-s', usb if usb_connected else wifi, 'shell', 'am', 'get-current-user']
    client.current_user(wifi)
    assert commands[-1][1] == (usb if usb_connected else wifi)


def test_same_model_phones_are_kept_separate_when_identity_is_unreadable(monkeypatch):
    client = adb_client.AdbClient(binary='adb')

    def execute(args, timeout=None):
        if args == ['devices', '-l']:
            return ('List of devices attached\n'
                    'USB123 device usb:1-2 model:Pixel_7_Pro\n'
                    '192.168.1.40:5555 device model:Pixel_7_Pro\n')
        raise AdbError('Cannot read identity')

    monkeypatch.setattr(client, '_execute', execute)
    assert len(client.devices()) == 2


def test_restart_reboots_the_phone(phone):
    restarted = []
    phone.reboot = restarted.append
    android_devices.restart_phone('R58M12345ABC')
    assert restarted == ['R58M12345ABC']


def test_busy_phone_names_the_job_and_its_account(phone, monkeypatch):
    monkeypatch.setattr(android_devices, "linked_profiles", lambda: [
        {"profile_id": "p2", "name": "P6_2", "runtime": {"device_serial": "R58M12345ABC", "android_user_id": 11}}])
    assert android_devices.hold_for_job("R58M12345ABC", "post:e1", "p2")
    try:
        assert android_devices.busy_message("R58M12345ABC") == "This phone is posting for P6_2. The screen opens when it finishes."
        assert android_devices.view_only_message("R58M12345ABC") == "Posting for P6_2. View only until it finishes."
        # The job's own account can be watched; any other user would need a switch.
        assert android_devices.watch_job("R58M12345ABC", 11) is True
        assert android_devices.watch_job("R58M12345ABC", 10) is False
        with pytest.raises(android_devices.PhoneBusy, match="posting for P6_2"):
            android_devices.show_if_on_screen("R58M12345ABC", 10)
    finally:
        android_devices.release_job("R58M12345ABC")
    assert android_devices.job_account("R58M12345ABC") is None
    assert android_devices.watch_job("R58M12345ABC", 11) is False


def test_job_without_a_known_account_can_be_watched_on_the_user_on_screen(phone):
    phone.current = 10
    assert android_devices.hold_for_job("R58M12345ABC", "warming:e1")
    try:
        assert android_devices.watch_job("R58M12345ABC", 10) is True
        assert android_devices.watch_job("R58M12345ABC", 11) is False
        assert android_devices.busy_message("R58M12345ABC").startswith("This phone is warming up.")
    finally:
        android_devices.release_job("R58M12345ABC")


def test_restart_is_refused_while_a_job_holds_the_phone(phone):
    restarted = []
    phone.reboot = restarted.append
    assert android_devices.hold_for_job('R58M12345ABC', 'post:1')
    try:
        with pytest.raises(AdbError, match='is posting'):
            android_devices.restart_phone('R58M12345ABC')
    finally:
        android_devices.release_job('R58M12345ABC')
    assert restarted == []


def test_restart_is_refused_during_a_user_switch(phone):
    restarted = []
    phone.reboot = restarted.append
    with android_devices.phone_lock('R58M12345ABC'):
        with pytest.raises(AdbError, match='already switching'):
            android_devices.restart_phone('R58M12345ABC')
    assert restarted == []


def test_reboot_targets_only_the_chosen_phone(monkeypatch):
    client = adb_client.AdbClient(binary='adb')
    commands = []

    def execute(args, timeout=None):
        commands.append(args)
        return 'List of devices attached\nUSB123 device usb:1-2 model:Pixel\n' if args == ['devices', '-l'] else 'USB123\n'

    monkeypatch.setattr(client, '_execute', execute)
    client.reboot('USB123')
    assert commands[-1] == ['-s', 'USB123', 'reboot']


WIFI_NAME = 'adb-28131FDH300G60-UJrerS._adb-tls-connect._tcp'


def test_wifi_name_identifies_the_phone_when_its_serial_cannot_be_read(monkeypatch):
    client = adb_client.AdbClient(binary='adb')

    def execute(args, timeout=None):
        if args == ['devices', '-l']:
            return ('List of devices attached\n'
                    '28131FDH300G60 device usb:1-2 model:Pixel_7_Pro\n'
                    f'{WIFI_NAME} device model:Pixel_7_Pro\n')
        if args[1] == '28131FDH300G60':
            return '28131FDH300G60\n'
        raise AdbError('Cannot read identity')

    monkeypatch.setattr(client, '_execute', execute)
    devices_list = client.devices()
    assert [device['serial'] for device in devices_list] == ['28131FDH300G60']
    assert devices_list[0]['connection'] == 'usb' and WIFI_NAME in devices_list[0]['aliases']


@pytest.mark.parametrize('name', ['192.168.1.40:5555', 'adb-OTHER-abc._adb-tls-connect._tcp', 'adb-x', 'R58M12345ABC'])
def test_other_phones_are_not_folded_into_this_one(phone, monkeypatch, name):
    usb = '28131FDH300G60'
    android_devices.DEVICES_FILE.write_text(json.dumps({'devices': {
        usb: {'serial': usb, 'label': 'Mine'}, name: {'serial': name, 'label': 'Other'}}}))
    monkeypatch.setattr(phone, 'devices', lambda: [
        {'serial': usb, 'aliases': [usb], 'state': 'device', 'connection': 'usb', 'model': 'Pixel'}])
    android_devices.list_devices()
    assert set(android_devices.load_store()['devices']) == {usb, name}


def test_saved_wifi_entry_folds_into_its_phone_without_a_wifi_connection(phone, monkeypatch):
    usb = '28131FDH300G60'
    android_devices.DEVICES_FILE.write_text(json.dumps({'devices': {
        usb: {'serial': usb, 'label': 'My phone', 'role': 'primary', 'pin': None},
        WIFI_NAME: {'serial': WIFI_NAME, 'label': 'Pixel 7 Pro', 'switch_from_app_only': False},
    }}))
    profile = android_devices.PROFILES_DIR / 'profile_001'
    profile.mkdir()
    (profile / 'config.json').write_text(json.dumps(
        {'runtime': {'kind': 'android_user', 'device_serial': WIFI_NAME, 'android_user_id': 10}}))
    monkeypatch.setattr(phone, 'devices', lambda: [
        {'serial': usb, 'aliases': [usb], 'state': 'device', 'connection': 'usb', 'model': 'Pixel'}])
    result = android_devices.list_devices()['devices']
    assert [device['serial'] for device in result] == [usb]
    assert result[0]['label'] == 'My phone'
    assert result[0]['switch_from_app_only'] is False  # Only what the phone's record lacked is kept.
    assert result[0]['profile_count'] == 1
    saved = android_devices.load_store()['devices'][usb]
    assert saved['role'] == 'primary' and saved['aliases'] == sorted([usb, WIFI_NAME])
    assert android_devices.canonical_serial(WIFI_NAME) == usb


def test_inventory_merges_saved_transports_without_losing_accounts_or_settings(phone, monkeypatch):
    usb, wifi = 'R58M12345ABC', '192.168.1.40:5555'
    android_devices.DEVICES_FILE.write_text(json.dumps({'devices': {
        usb: {'serial': usb, 'label': 'My phone', 'pin': '1234'},
        wifi: {'serial': wifi, 'label': 'Pixel', 'switch_from_app_only': False},
    }}))
    profile = android_devices.PROFILES_DIR / 'profile_001'
    profile.mkdir()
    original = {'runtime': {'kind': 'android_user', 'device_serial': wifi, 'android_user_id': 10}}
    (profile / 'config.json').write_text(json.dumps(original))
    monkeypatch.setattr(phone, 'devices', lambda: [
        {'serial': usb, 'aliases': [usb, wifi], 'state': 'device', 'connection': 'usb', 'model': 'Pixel'}])
    result = android_devices.list_devices()['devices']
    assert len(result) == 1
    assert result[0]['label'] == 'My phone'
    assert result[0]['pin_set'] is True
    assert result[0]['switch_from_app_only'] is False
    assert result[0]['profile_count'] == 1
    assert set(android_devices.load_store()['devices']) == {usb}
    assert android_devices.read_profile_runtime('profile_001')['device_serial'] == usb
    assert json.loads((profile / 'config.json').read_text()) == original
    # Unplugging Wi-Fi must retain its remembered alias for accounts and locks.
    monkeypatch.setattr(phone, 'devices', lambda: [
        {'serial': usb, 'aliases': [usb], 'state': 'device', 'connection': 'usb', 'model': 'Pixel'}])
    assert android_devices.list_devices()['devices'][0]['profile_count'] == 1
    assert wifi in android_devices.load_store()['devices'][usb]['aliases']
    # A job accepted before alias discovery must still reserve the physical phone.
    from backend.core.resources import phone_reservations
    assert phone_reservations.acquire(wifi, 'post:old')[0]
    assert android_devices.job_on(usb) == 'post:old'
    assert not android_devices.hold_for_job(usb, 'post:new')
    android_devices.release_job(usb)
    assert android_devices.job_on(wifi) is None
    assert android_devices.hold_for_job(wifi, 'post:1')
    try:
        assert android_devices.job_on(usb) == 'post:1'
        assert not android_devices.hold_for_job(usb, 'post:2')
        with pytest.raises(AdbError, match='is posting'):
            with android_devices.phone_lock(usb):
                pass
    finally:
        android_devices.release_job(wifi)


def test_owner_live_view_switches_to_user_zero(phone, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.services import android_live
    monkeypatch.setenv('MANAGER_API_TOKEN', 'owner-view-token')

    async def no_screen(serial):
        raise android_live.LiveViewError('test screen connection')

    monkeypatch.setattr(android_live, 'open_session', no_screen)
    app = FastAPI()
    app.include_router(devices.router)
    with TestClient(app).websocket_connect(
        '/api/devices/R58M12345ABC/live?user_id=0&access_token=owner-view-token'
    ) as ws:
        message = ws.receive_json()
        statuses = []
        while message['type'] == 'status':
            statuses.append(message['message'])
            message = ws.receive_json()
        assert message == {'type': 'error', 'message': 'test screen connection'}
    assert statuses[0] == 'Switching the phone to this user…'
    assert statuses[-1] == 'Starting the screen stream…'
    assert phone.switched == [0]
    assert phone.settings == {}


def test_live_view_follows_a_switch_already_running_instead_of_failing(phone, monkeypatch):
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.services import android_live
    monkeypatch.setenv('MANAGER_API_TOKEN', 'follow-token')
    monkeypatch.setattr(devices, 'SWITCH_FOLLOW_INTERVAL_S', 0.01)

    async def no_screen(serial):
        raise android_live.LiveViewError('test screen connection')

    monkeypatch.setattr(android_live, 'open_session', no_screen)
    stepped, finish = threading.Event(), threading.Event()

    def other_switch():
        with android_devices.phone_lock('R58M12345ABC'):
            android_devices.note_step('R58M12345ABC', 'Starting the Android user…')
            stepped.set()
            finish.wait(5)

    worker = threading.Thread(target=other_switch)
    worker.start()
    stepped.wait(5)
    app = FastAPI()
    app.include_router(devices.router)
    with TestClient(app).websocket_connect(
        '/api/devices/R58M12345ABC/live?user_id=0&access_token=follow-token'
    ) as ws:
        assert ws.receive_json() == {'type': 'status', 'message': 'Starting the Android user…'}
        finish.set()
        worker.join(5)
        message = ws.receive_json()
        while message['type'] == 'status':
            message = ws.receive_json()
        assert message == {'type': 'error', 'message': 'test screen connection'}
    assert android_devices.switch_step('R58M12345ABC') is None


def test_auto_warming_starts_per_phone_from_the_old_global_switch_and_new_phones_start_off(phone, monkeypatch):
    from backend.services.resource_service import settings_manager
    android_devices.scan_device("R58M12345ABC")
    store = android_devices.load_store()
    store.pop("auto_warming_per_device", None)
    store["devices"]["R58M12345ABC"].pop("auto_warming", None)
    android_devices._save_store(store)
    monkeypatch.setattr(type(settings_manager), "auto_warming", property(lambda self: True))
    assert android_devices.auto_warming_on("R58M12345ABC") is True  # it was on for everyone
    store = android_devices.load_store()
    store["devices"]["NEWPHONE"] = {"serial": "NEWPHONE", "label": "New"}
    android_devices._save_store(store)
    assert android_devices.auto_warming_on("NEWPHONE") is False


def test_a_phones_auto_warming_switch_is_saved_and_listed(phone):
    android_devices.scan_device("R58M12345ABC")
    android_devices.update_device_settings("R58M12345ABC", auto_warming=True)
    assert android_devices.auto_warming_on("R58M12345ABC") is True
    assert android_devices.auto_warming_phones()["R58M12345ABC"]["enabled"] is True
    listed = {device["serial"]: device for device in android_devices.list_devices()["devices"]}
    assert listed["R58M12345ABC"]["auto_warming"] is True
    android_devices.update_device_settings("R58M12345ABC", auto_warming=False)
    assert android_devices.auto_warming_on("R58M12345ABC") is False


def test_scanned_users_carry_who_phone_manager_last_found_logged_in(monkeypatch):
    from backend.modules.phone_manager import library as phone_library
    monkeypatch.setattr(phone_library, "current_holders", lambda phone=None: [
        {"phone": "R3CM40PLZ4F", "user_id": 11, "user_serial": 111, "uid": "61500000001", "name": "Ann", "how": "pm_read", "at": 5.0},
        {"phone": "R3CM40PLZ4F", "user_id": 12, "user_serial": 122, "uid": None, "name": None, "how": "pm_read", "at": 6.0},
        {"phone": "R3CM40PLZ4F", "user_id": 13, "user_serial": 999, "uid": "61500000003", "name": "Old", "how": "pm_read", "at": 1.0},
        {"phone": "OTHERPHONE", "user_id": 14, "user_serial": 144, "uid": "61500000004", "name": "Elsewhere", "how": "pm_read", "at": 1.0},
    ])
    monkeypatch.setattr(android_devices, "_page_admins", lambda: ({}, {}))
    device = {"serial": "R3CM40PLZ4F", "last_scan": {"users": [
        {"user_id": 11, "user_serial": 111}, {"user_id": 12, "user_serial": 122},
        {"user_id": 13, "user_serial": 133}, {"user_id": 14, "user_serial": 144}]}}
    users = android_devices.with_facebook_identities(device)["last_scan"]["users"]
    assert users[0]["facebook_identity"] == {"uid": "61500000001", "name": "Ann", "how": "pm_read", "at": 5.0}
    assert users[1]["facebook_identity"]["uid"] is None  # read: nobody logged in
    assert users[2]["facebook_identity"] is None  # user 13 was made again since that read
    assert users[3]["facebook_identity"] is None  # another phone's user 14
    assert "facebook_identity" not in device["last_scan"]["users"][0]  # the saved scan is not changed


def test_scanned_users_carry_the_pages_their_facebook_account_belongs_to(monkeypatch, tmp_path):
    from backend.modules.phone_manager import library as phone_library
    monkeypatch.setattr(phone_library, "current_holders", lambda phone=None: [
        {"phone": "R3CM40PLZ4F", "user_id": 11, "user_serial": 111, "uid": "61500000001", "name": "Ann", "how": "read", "at": 5.0}])
    monkeypatch.setattr(android_devices, "_page_admins", lambda: (
        {"61500000001": {"200", "100"}, "61500000002": {"300"}}, {"100": "Daily", "200": "Sports", "300": "Music"}))
    monkeypatch.setattr(android_devices, "_page_admin_counts", lambda: {"100": {"live": 1, "total": 2}})
    monkeypatch.setattr(android_devices, "PROFILES_DIR", tmp_path)
    (tmp_path / "bob").mkdir()
    (tmp_path / "bob" / "config.json").write_text(json.dumps({"account": {"facebook_uid": "61500000002", "page_id": "100"}}))
    device = {"serial": "R3CM40PLZ4F", "last_scan": {"users": [
        {"user_id": 11, "user_serial": 111}, {"user_id": 12, "user_serial": 122, "profile_id": "bob"},
        {"user_id": 13, "user_serial": 133}]}}
    users = android_devices.with_facebook_identities(device)["last_scan"]["users"]
    assert [(p["name"], p["working"]) for p in users[0]["facebook_pages"]] == [("Daily", False), ("Sports", False)]
    assert [(p["name"], p["working"]) for p in users[1]["facebook_pages"]] == [("Daily", True), ("Music", False)]
    assert users[2]["facebook_pages"] == []
    daily = users[1]["facebook_pages"][0]
    assert (daily["live_admins"], daily["admin_count"]) == (1, 2)
    assert users[1]["facebook_pages"][1]["admin_count"] is None


def test_only_su_or_a_root_manager_app_counts_as_rooted():
    off = "adbroot=Result: Parcel(\t00000000 00000000   '........')"
    on = "adbroot=Result: Parcel(\t00000000 00000001   '........')"
    assert adb_client.parse_root_signs("su=\napps=\nadbroot=\ndebuggable=0\n") == {"rooted": False, "reasons": []}
    # LineageOS userdebug with Rooted debugging turned off: its adbroot service still runs, but it is not root.
    assert adb_client.parse_root_signs(f"su=\napps=\n{off}\ndebuggable=0") == {"rooted": False, "reasons": []}
    # Rooted debugging on: root only through ADB, no su for apps.
    lineage = adb_client.parse_root_signs(f"su=\napps=\n{on}\ndebuggable=0")
    assert lineage == {"rooted": True, "reasons": ["rooted debugging"]}
    assert adb_client.parse_root_signs("su=\napps=\nadbroot=\ndebuggable=1")["reasons"] == ["rooted debugging"]
    found = adb_client.parse_root_signs("su=/system/bin/su\napps=package:com.topjohnwu.magisk package:me.weishu.kernelsu")
    assert found == {"rooted": True, "reasons": ["Magisk", "KernelSU", "su"]}
    # A root manager app alone (installed to patch a boot image) is not root and is not reported.
    assert adb_client.parse_root_signs("su=\napps=package:com.topjohnwu.magisk\nadbroot=\ndebuggable=0") == \
        {"rooted": False, "reasons": []}
    assert adb_client.parse_root_signs("error: device offline") is None


def test_adb_root_is_available_only_when_it_can_work():
    off = "adbroot=Result: Parcel(\t00000000 00000000   '........')"
    on = "adbroot=Result: Parcel(\t00000000 00000001   '........')"
    assert adb_client.parse_root_available(f"id=2000\ndebuggable=0\n{off}") is False
    assert adb_client.parse_root_available(f"id=2000\ndebuggable=0\n{on}") is True
    assert adb_client.parse_root_available("id=2000\ndebuggable=1\nadbroot=") is True
    assert adb_client.parse_root_available("id=0\ndebuggable=0\nadbroot=") is True
    # No adbroot service (a stock build): the reply is an error, not a parcel.
    assert adb_client.parse_root_available("id=2000\ndebuggable=0\nadbroot=service: Service adbroot_service does not exist") is False


def test_an_account_without_a_name_takes_its_facebook_name_once_known(phone, tmp_path):
    android_devices.scan_device("R58M12345ABC")
    user = next(row for row in android_devices.load_store()["devices"]["R58M12345ABC"]["last_scan"]["users"]
                if row["user_id"] == 10)
    profile = android_devices.import_user("R58M12345ABC", 10, "  ")
    # A stand-in until the phone shows who is logged in.
    assert profile["name"] == user["name"] and profile["account"][android_devices.NAME_FROM_FACEBOOK] is True
    assert android_devices.fill_facebook_name(profile["id"], "Sok Dara")
    config = json.loads((tmp_path / "profiles" / profile["id"] / "config.json").read_text())
    assert config["name"] == "Sok Dara" and android_devices.NAME_FROM_FACEBOOK not in config["account"]
    # Only once, and never over a name someone chose.
    assert not android_devices.fill_facebook_name(profile["id"], "Someone else")
    chosen = android_devices.import_user("R58M12345ABC", 11, "News page")
    assert android_devices.NAME_FROM_FACEBOOK not in chosen["account"]
    assert not android_devices.fill_facebook_name(chosen["id"], "Someone else")


def test_running_users_are_read_live_from_the_phone(phone):
    assert android_devices.running_users('R58M12345ABC') == {"current_user": 10, "running": [0, 10]}


def test_stop_all_users_switches_to_the_main_user_then_stops_the_rest(phone):
    phone.users_list = [AndroidUser(u.user_id, u.name, u.flags, True) for u in phone.users_list]
    result = android_devices.stop_all_users('R58M12345ABC')
    assert phone.switched == [0]
    assert result == {"switched_to_main": True, "stopped": [10, 11], "failed": []}
    assert android_devices.running_users('R58M12345ABC')["running"] == [0]


def test_stop_all_users_reports_a_user_android_kept(phone):
    phone.current = 0

    def refuse(serial, user_id):
        raise AdbError("Can't stop user")
    phone.stop_user = refuse
    result = android_devices.stop_all_users('R58M12345ABC')
    assert phone.switched == []
    assert result["stopped"] == [] and result["failed"] == [{"user_id": 10, "error": "Can't stop user"}]


def test_stop_all_users_is_refused_while_a_job_holds_the_phone(phone):
    assert android_devices.hold_for_job('R58M12345ABC', 'post:1')
    try:
        with pytest.raises(AdbError, match='is posting'):
            android_devices.stop_all_users('R58M12345ABC')
    finally:
        android_devices.release_job('R58M12345ABC')
    assert phone.switched == [] and phone.stopped == ()


def _identity_elsewhere(phone, tmp_path, monkeypatch, owner_runtime=None):
    """User 10 holds an identity that a PC account (or one on `owner_runtime`'s phone) already is, on proxy p1."""
    pool = tmp_path / "proxy_pool.json"
    pool.write_text(json.dumps([
        {"id": "p1", "host": "10.0.0.1", "port": 1080, "type": "socks5", "assigned": True,
         "profile_id": "pc1", "profile_ids": ["pc1"]},
        {"id": "p2", "host": "10.0.0.2", "port": 1080, "type": "socks5", "assigned": False, "profile_id": None}]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)
    owner = android_devices.PROFILES_DIR / "pc1"
    owner.mkdir()
    (owner / "config.json").write_text(json.dumps({"id": "pc1", "name": "Iconic Frontline", "runtime": owner_runtime or {},
                                                   "network": {"mode": "pool", "proxy_id": "p1"},
                                                   "account": {"facebook_uid": "61500000000001"}}))
    monkeypatch.setattr(android_devices, "_identity_source", lambda *_args: {"uid": "61500000000001", "name": "Iconic"})
    android_devices.scan_device("R58M12345ABC")
    return pool


@pytest.fixture(params=("legacy", "sqlite"))
def identity_storage(request, tmp_path, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def activate(pool):
        if request.param == "legacy":
            yield
            return
        from backend.db.accounts_domain import ACCOUNTS
        from backend.db.core import Database
        from backend.db.cutover import cutover_settings
        from backend.db.domain_cutover import import_domain
        from backend.db.migrate import migrate, phase3_migrations
        from backend.db.runtime import bind

        data = tmp_path / "data"
        data.mkdir()
        device_file = data / "android_devices.json"
        android_devices.DEVICES_FILE.rename(device_file)
        monkeypatch.setattr(android_devices, "DEVICES_FILE", device_file)
        pool_file = tmp_path / "proxies" / "proxy_pool.json"
        pool_file.parent.mkdir()
        pool.rename(pool_file)
        monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool_file)
        database = Database(data / "app.sqlite3")
        migrate(database, phase3_migrations())
        cutover_settings(database)
        import_domain(tmp_path, database, ACCOUNTS)
        with bind(database):
            yield

    return activate


def test_an_identity_already_an_account_elsewhere_asks_for_the_same_proxy(phone, tmp_path, monkeypatch, identity_storage):
    with identity_storage(_identity_elsewhere(phone, tmp_path, monkeypatch)):
        _assert_confirmed_identity_share()


def _assert_confirmed_identity_share():
    for kwargs in ({"proxy_id": "p2"}, {"proxy_id": "p2", "share_identity": True}, {"proxy_id": "p1"}):
        with pytest.raises(android_devices.IdentityTaken) as error:
            android_devices.import_user("R58M12345ABC", 10, **kwargs)
        assert error.value.can_share and error.value.proxy == {"id": "p1", "label": "10.0.0.1:1080"}
    assert android_devices.linked_profiles() == []

    # Confirmed, on the owner's proxy: it joins that proxy even though the limit per proxy is 1.
    profile = android_devices.import_user("R58M12345ABC", 10, proxy_id="p1", share_identity=True)
    assert profile["account"]["facebook_uid"] == "61500000000001"
    assert profile["account"]["shares_identity_with"] == "pc1"
    assert set(proxy_service.load_proxy_pool()[0]["profile_ids"]) == {"pc1", profile["id"]}


def test_an_identity_already_an_account_on_the_same_phone_is_never_shared(phone, tmp_path, monkeypatch, identity_storage):
    pool = _identity_elsewhere(phone, tmp_path, monkeypatch,
                              {"kind": android_devices.ANDROID_RUNTIME, "device_serial": "R58M12345ABC", "android_user_id": 11})
    with identity_storage(pool):
        with pytest.raises(android_devices.IdentityTaken, match="on this phone") as error:
            android_devices.import_user("R58M12345ABC", 10, proxy_id="p1", share_identity=True)
        assert error.value.can_share is False


def test_the_import_route_answers_an_identity_taken_with_its_proxy(phone, tmp_path, monkeypatch):
    from backend.routers import devices as devices_router
    _identity_elsewhere(phone, tmp_path, monkeypatch)
    with pytest.raises(HTTPException) as error:
        devices_router.import_user("R58M12345ABC", 10, devices_router.UserImportRequest(proxy_id="p1"))
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "identity_taken" and error.value.detail["can_share"] is True
    assert error.value.detail["proxy"] == {"id": "p1", "label": "10.0.0.1:1080"}


def test_a_companion_label_for_an_account_no_longer_on_the_user_is_not_offered_to_add(monkeypatch, tmp_path):
    from backend.modules.phone_manager import library as phone_library
    monkeypatch.setattr(phone_library, "current_holders", lambda phone=None: [
        {"phone": "R3CM40PLZ4F", "user_id": 23, "user_serial": 23, "uid": "615EMPIRE", "name": "Natan", "how": "restored", "at": 5.0},
        {"phone": "R3CM40PLZ4F", "user_id": 24, "user_serial": 24, "uid": "615OTHER", "name": "X", "how": "read", "at": 5.0}])
    monkeypatch.setattr(android_devices, "_page_admins", lambda: ({}, {}))
    monkeypatch.setattr(android_devices, "PROFILES_DIR", tmp_path)
    for folder, config in {
        # A restore unlinked Widodo from user 23.
        "widodo": {"name": "Widodo Zein", "account": {"facebook_uid": "615WIDODO"}, "runtime": {
            "kind": "android", "device_serial": "R3CM40PLZ4F", "android_user_id": None,
            "detached": {"android_user_id": 23, "android_user_serial": 23}}},
        # Linked elsewhere, but user 24 holds another UID.
        "cara": {"name": "Cara", "account": {"facebook_uid": "615CARA"}},
        "dan": {"name": "Dan", "account": {"facebook_uid": "615DAN"}},
    }.items():
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "config.json").write_text(json.dumps(config))

    def agent(profile_id):
        return {"readable": True, "account": {"profile_id": profile_id, "name": profile_id.title()}}
    device = {"serial": "R3CM40PLZ4F", "last_scan": {"users": [
        {"user_id": 23, "user_serial": 23, "agent": agent("widodo")},
        {"user_id": 24, "user_serial": 24, "agent": agent("cara")},
        {"user_id": 25, "user_serial": 25, "agent": agent("dan")},  # nothing seen: the label stands
        {"user_id": 26, "user_serial": 26, "agent": agent("elsewhere")}]}}  # another PC's account
    users = android_devices.with_facebook_identities(device)["last_scan"]["users"]
    assert users[0]["agent"]["account"]["profile_id"] is None
    assert "Widodo Zein was unlinked" in users[0]["agent_note"]
    assert users[1]["agent"]["account"]["profile_id"] is None
    assert "no longer holds Cara" in users[1]["agent_note"]
    assert users[2]["agent"]["account"]["profile_id"] == "dan" and not users[2].get("agent_note")
    assert users[3]["agent"]["account"]["profile_id"] == "elsewhere"
    assert device["last_scan"]["users"][0]["agent"]["account"]["profile_id"] == "widodo"  # saved scan untouched
