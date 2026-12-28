import json

import pytest

from backend.services import adb_client, android_devices, android_network, proxy_service

PROXY = {"id": "la", "host": "9.142.198.36", "port": 5703, "exit_ip": "9.142.198.36", "assigned": False, "profile_id": None}
STATUS = {"ok": True, "version": "0.2.0-poc", "service_running": True, "tunnel_up": True, "engine_running": True,
          "proxy": "9.142.198.36:5703", "always_on": True, "lockdown": True, "last_error": None}
# Recorded from Android user 11 on a Pixel 10 Pro XL.
CHECK = {"ok": True, "dns": {"address": "104.20.44.133", "via_tunnel": False},
         "exit": {"ip": "9.142.198.36", "country": "United States", "timezone": "America/Los_Angeles"},
         "trace_ipv4": {"ip": "9.142.198.36", "location": "US"}, "trace_ipv6": {"error": "Connection reset"}}


def reply(payload):
    return "Result: Bundle[{json=" + json.dumps(payload) + "}]\n"


class FakePhone:
    def __init__(self):
        self.replies = {"status": reply(STATUS), "check": reply(CHECK)}
        self.calls = []

    def shell(self, serial, *command, timeout=None):
        method = command[command.index("--method") + 1]
        self.calls.append((serial, command[command.index("--user") + 1], method))
        return self.replies[method]


@pytest.fixture
def account(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    (root / "profile_020").mkdir(parents=True)
    (root / "profile_020" / "config.json").write_text(json.dumps({
        "id": "profile_020", "name": "1", "network": {"mode": "pool", "proxy_id": "la"},
        "runtime": {"kind": "android_user", "device_serial": "PIXEL", "android_user_id": 11, "android_user_serial": 111},
        "android_network": {"status": "not_set_up"}}))
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([PROXY]))
    monkeypatch.setattr(android_network, "PROFILES_DIR", root)
    monkeypatch.setattr(android_devices, "PROFILES_DIR", root)
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "devices.json")
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)
    from backend.services import account_activity
    monkeypatch.setattr(account_activity, "ACTIVITY_FILE", tmp_path / "account_activity.json")
    phone = FakePhone()
    monkeypatch.setattr(android_network, "_client", lambda: phone)
    # The PC's own check of the proxy: by default it sees the exit the pool already knows.
    from backend.services import proxy_check
    monkeypatch.setattr(proxy_check, "refresh_exit", lambda proxy_id: dict(PROXY))
    return phone, root / "profile_020" / "config.json"


def test_verify_checks_inside_the_android_user_and_saves_the_result(account):
    phone, config = account
    assert android_network.network_status("profile_020")["state"] == "tunnel_on"
    result = android_network.verify("profile_020")
    assert (result["status"], result["exit_ip"], result["exit_timezone"]) == ("verified", "9.142.198.36", "America/Los_Angeles")
    assert ("PIXEL", "11", "check") in phone.calls
    assert json.loads(config.read_text())["android_network"]["status"] == "verified"


def test_verify_puts_the_fresh_companion_reading_on_the_devices_row(account):
    """A scan keeps a stopped user's last reading; Verify must replace one taken before the proxy was sent."""
    phone, _ = account
    android_devices.DEVICES_FILE.write_text(json.dumps({"devices": {"PIXEL": {"last_scan": {"users": [
        {"user_id": 11, "agent": {"readable": True, "proxy": None}}, {"user_id": 12, "agent": None}]}}}}))
    phone.replies["status"] = reply({**STATUS, "saved_proxy": "9.142.198.36:5703", "saved_username": "u1",
                                     "account": {"profile_id": "profile_020", "name": "1", "password": "x"}})
    android_network.verify("profile_020")
    users = json.loads(android_devices.DEVICES_FILE.read_text())["devices"]["PIXEL"]["last_scan"]["users"]
    assert users[0]["agent"]["proxy"] == {"host": "9.142.198.36", "port": 5703, "username": "u1"}
    assert users[0]["agent"]["account"]["profile_id"] == "profile_020" and "password" not in users[0]["agent"]["account"]
    assert users[1]["agent"] is None


@pytest.mark.parametrize("change, reason", [
    ({"proxy": "1.2.3.4:1080"}, "uses proxy 1.2.3.4:1080"),
    ({"lockdown": False}, "kill switch"),
    ({"tunnel_up": False}, "not running"),
])
def test_wrong_setup_is_blocked_without_running_the_check(account, change, reason):
    phone, _ = account
    phone.replies["status"] = reply({**STATUS, **change})
    result = android_network.verify("profile_020")
    assert result["status"] == "blocked" and reason in result["reason"]
    assert all(method != "check" for *_, method in phone.calls)


@pytest.mark.parametrize("change, reason", [
    ({"exit": {"ip": "203.0.113.9"}}, "leaves from 203.0.113.9"),
    ({"trace_ipv4": {"ip": "203.0.113.9"}}, "second check"),
    ({"trace_ipv6": {"ip": "2001:db8::1"}}, "IPv6"),
    ({"exit": {"error": "timeout"}}, "could not be measured"),
])
def test_any_traffic_outside_the_proxy_blocks(account, change, reason):
    phone, _ = account
    phone.replies["check"] = reply({**CHECK, **change})
    result = android_network.verify("profile_020")
    assert result["status"] == "blocked" and reason in result["reason"]


MOVED = {"exit": {"ip": "66.93.238.212", "timezone": "America/Los_Angeles"},
         "trace_ipv4": {"ip": "66.93.238.212", "location": "US"}}


def pc_sees(monkeypatch, **fresh):
    from backend.services import proxy_check
    seen = []
    monkeypatch.setattr(proxy_check, "refresh_exit", lambda proxy_id: seen.append(proxy_id) or {**PROXY, **fresh})
    return seen


def test_a_proxy_exit_that_moved_passes_once_the_pc_sees_the_same_new_ip(account, monkeypatch):
    """Decodo, December 2026: three phones on one port left from a new exit hours after the pool's check."""
    phone, _ = account
    phone.replies["check"] = reply({**CHECK, **MOVED})
    seen = pc_sees(monkeypatch, exit_ip="66.93.238.212")
    result = android_network.verify("profile_020")
    assert (result["status"], result["exit_ip"]) == ("verified", "66.93.238.212")
    assert seen == ["la"]


def test_a_phone_exit_the_pc_does_not_see_through_the_proxy_stays_blocked(account, monkeypatch):
    phone, _ = account
    phone.replies["check"] = reply({**CHECK, **MOVED})
    pc_sees(monkeypatch, exit_ip="198.145.170.160")
    result = android_network.verify("profile_020")
    assert result["status"] == "blocked" and "leaves from 66.93.238.212" in result["reason"]


def test_an_exit_that_moved_to_another_timezone_starts_the_trip_for_every_account_on_it(account, monkeypatch, tmp_path):
    phone, config = account
    other = tmp_path / "profiles" / "profile_021"
    other.mkdir()
    (other / "config.json").write_text(json.dumps({"id": "profile_021", "name": "2", "network": {"mode": "pool", "proxy_id": "la"}}))
    moved = tmp_path / "profiles" / "profile_022"   # listed on the proxy but already given another one
    moved.mkdir()
    (moved / "config.json").write_text(json.dumps({"id": "profile_022", "name": "3", "network": {"mode": "pool", "proxy_id": "ny"}}))
    from backend.services import account_activity
    monkeypatch.setattr(account_activity, "last_active", lambda *a, **k: None)
    phone.replies["check"] = reply({**CHECK, **MOVED})
    pc_sees(monkeypatch, exit_ip="66.93.238.212", timezone="America/New_York", country_code="US",
            profile_ids=["profile_020", "profile_021", "profile_022"])
    result = android_network.verify("profile_020")
    assert result["status"] == "travelling" and "travelling there" in result["reason"]
    for path in (config, other / "config.json"):
        restart = json.loads(path.read_text())["account"]["proxy_restart"]
        assert restart["travel_until"] > restart["since"]
    assert "account" not in json.loads((moved / "config.json").read_text())


def test_missing_companion_app_is_not_set_up(account):
    phone, config = account
    phone.replies["status"] = "Error while accessing provider:com.isolatedbrowser.agent.control\n"
    result = android_network.verify("profile_020")
    assert result["status"] == "not_set_up"
    assert json.loads(config.read_text())["android_network"]["status"] == "not_set_up"


def test_bad_account_ids_are_rejected(account):
    with pytest.raises(android_devices.DeviceNotFound):
        android_network.network_status("../etc")


class FakeTwoUserPhone(FakePhone):
    """Users 11 and 12 running; 12 is on screen and the phone is on another account's time."""

    def __init__(self):
        super().__init__()
        self.running = {0, 11, 12}
        self.current = 12
        self.zone, self.auto = "America/New_York", False
        self.stopped = []
        self.dns_ready_after = 0
        self.settings = {}

    def setting(self, serial, namespace, key, user_id=None):
        return self.settings.get((user_id, namespace, key))

    def put_setting(self, serial, namespace, key, value, user_id=None):
        self.settings[(user_id, namespace, key)] = value

    def focused_window(self, serial):
        return "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"

    agent_version = None  # the companion app's version on the phone; None: the bundled one

    def package_version(self, serial, package):
        from backend.services import android_setup
        return self.agent_version or json.loads(android_setup.AGENT_MANIFEST.read_text())["version_name"]

    def users(self, serial):
        return [adb_client.AndroidUser(uid, str(uid), 0, uid in self.running) for uid in (0, 11, 12)]

    def user_serials(self, serial):
        return {0: 0, 11: 111, 12: 112}

    def switch_user(self, serial, user_id):
        self.running.add(user_id)
        self.current = user_id

    def current_user(self, serial):
        return self.current

    def screen_awake(self, serial):
        return True

    def lock_screen_showing(self, serial):
        return False

    def stop_user(self, serial, user_id):
        assert user_id != self.current, "Android refuses to stop the user on screen"
        self.running.discard(user_id)
        self.stopped.append(user_id)

    def timezone_state(self, serial):
        return {"zone": self.zone, "auto": self.auto}

    switcher = True  # someone turned the phone's switcher back on in Settings

    def root_signs(self, serial):
        return {"rooted": False, "reasons": []}

    def root_available(self, serial):
        return True

    def user_switcher_enabled(self, serial):
        return self.switcher

    def set_user_switcher(self, serial, enabled):
        self.switcher = enabled

    def set_timezone(self, serial, zone):
        self.zone, self.auto = zone, False

    privacy = {"location_off": True, "facebook_location_blocked": True, "scanning_off": True,
               "mobile_data_off": True, "sim_present": False, "sim_country": None, "language": "en-US"}
    privacy_applied = 0

    def apply_privacy(self, serial, user_id, language="en-US"):
        self.privacy_applied += 1

    media_granted = 0

    def grant_media(self, serial, user_id):
        self.media_granted += 1

    def privacy_state(self, serial, user_id, language="en-US"):
        return dict(self.privacy)

    def shell(self, serial, *command, timeout=None):
        if command[command.index("--method") + 1] == "check" and self.dns_ready_after > 0:
            self.dns_ready_after -= 1
            self.calls.append((serial, "11", "check"))
            return reply({**CHECK, "exit": {"error": 'Unable to resolve host "ipwho.is"'}})
        return super().shell(serial, *command, timeout=timeout)


@pytest.fixture
def two_users(account, tmp_path, monkeypatch):
    phone = FakeTwoUserPhone()
    monkeypatch.setattr(android_network, "_client", lambda: phone)
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "devices.json")
    monkeypatch.setattr(android_devices, "SWITCH_POLL_S", 0)
    monkeypatch.setattr(android_network, "OPEN_RETRY_S", 0)
    pool = proxy_service.load_proxy_pool()
    pool[0]["timezone"] = "America/Los_Angeles"
    proxy_service.PROXY_POOL_FILE.write_text(json.dumps(pool))
    return phone


@pytest.mark.parametrize("live_serial", [None, 999])
def test_open_account_refuses_an_unverified_user_before_switching(two_users, monkeypatch, live_serial):
    monkeypatch.setattr(two_users, "user_serials", lambda serial: {} if live_serial is None else {11: live_serial})
    with pytest.raises(android_devices.DeviceNotFound, match="could not be verified"):
        android_network.open_account("profile_020")
    assert two_users.current == 12 and not two_users.stopped


def test_open_account_stops_other_users_sets_time_and_verifies(two_users, account):
    _, config = account
    pool = json.loads(proxy_service.PROXY_POOL_FILE.read_text())
    pool[0]["timezone"] = "America/Los_Angeles"
    proxy_service.PROXY_POOL_FILE.write_text(json.dumps(pool))
    two_users.dns_ready_after = 2  # the first checks run before Private DNS is back

    result = android_network.open_account("profile_020")

    assert result["ready"] is True and result["switch"]["current_user"] == 11
    assert two_users.stopped == [12] and two_users.running == {0, 11}
    assert result["timezone_set"] == "America/Los_Angeles" and two_users.zone == "America/Los_Angeles"
    assert result["network"]["status"] == "verified"
    assert json.loads(config.read_text())["android_network"]["status"] == "verified"
    assert two_users.switcher is False


def test_opening_an_account_writes_a_folder_its_stopped_user_missed(two_users, account, monkeypatch):
    from backend.services import android_ownership
    _, config = account
    synced = []
    monkeypatch.setattr(android_ownership, "try_sync_details", synced.append)
    android_network.open_account("profile_020")
    assert synced == []  # nothing waiting: no extra phone call
    data = json.loads(config.read_text())
    config.write_text(json.dumps({**data, android_ownership.DETAILS_PENDING: True}))
    android_network.open_account("profile_020")
    assert synced == ["profile_020"]


def test_open_account_side_by_side_matches_proxy_time_and_stops_only_the_user_it_left(two_users, account):
    android_devices._save_store({"devices": {"PIXEL": {"serial": "PIXEL", "label": "Pixel", "one_account_at_a_time": False}}})
    result = android_network.open_account("profile_020")
    # User 12 was on screen: the switch stops it. Side by side, no other user is stopped.
    assert result["ready"] is True and two_users.stopped == [12]
    assert result["timezone_set"] == "America/Los_Angeles" and two_users.zone == "America/Los_Angeles"


def test_open_account_uses_exact_proxy_zone_even_when_offsets_match(two_users):
    two_users.zone, two_users.auto = "America/Vancouver", False
    result = android_network.open_account("profile_020")
    assert result["timezone_set"] == "America/Los_Angeles"
    assert two_users.zone == "America/Los_Angeles" and two_users.auto is False


def test_open_account_does_not_rewrite_matching_manual_timezone(two_users, monkeypatch):
    two_users.zone, two_users.auto = "America/Los_Angeles", False
    def unexpected(*args):
        raise AssertionError("Matching manual timezone should not be rewritten")
    monkeypatch.setattr(two_users, "set_timezone", unexpected)
    assert android_network.open_account("profile_020")["timezone_set"] is None


def test_open_account_refuses_unapplied_timezone(two_users, monkeypatch):
    monkeypatch.setattr(two_users, "set_timezone", lambda *args: None)
    with pytest.raises(adb_client.AdbError, match="phone kept"):
        android_network.open_account("profile_020")
    assert all(method != "check" for *_, method in two_users.calls)


def test_open_account_refuses_unknown_proxy_timezone(two_users):
    pool = proxy_service.load_proxy_pool()
    pool[0].pop("timezone")
    proxy_service.PROXY_POOL_FILE.write_text(json.dumps(pool))
    with pytest.raises(ValueError, match="timezone is unknown"):
        android_network.open_account("profile_020")
    assert two_users.current == 12


def test_side_by_side_conflicting_proxy_timezones_are_rejected(two_users, monkeypatch):
    android_devices._save_store({"devices": {"PIXEL": {"one_account_at_a_time": False}}})
    monkeypatch.setattr(android_devices, "account_timezones", lambda serial: [
        {"name": "Other account", "timezone": "Asia/Phnom_Penh"}])
    with pytest.raises(ValueError, match="Other accounts.*different time"):
        android_network.open_account("profile_020")
    assert two_users.zone == "America/New_York"


def test_wrong_proxy_fails_at_once_without_waiting(two_users, account):
    two_users.replies["status"] = reply({**STATUS, "proxy": "1.2.3.4:1080"})
    result = android_network.open_account("profile_020")
    assert result["ready"] is False and "1.2.3.4:1080" in result["reason"]
    assert all(method != "check" for *_, method in two_users.calls)


def test_automation_never_opens_a_phone_account_without_a_proxy(monkeypatch):
    monkeypatch.setattr(android_network, "_account", lambda pid: ({}, {"device_serial": "PIXEL", "android_user_id": 11}, None))
    result = android_network.open_account("profile_020", job=True)
    assert result["ready"] is False and "phone's own internet" in result["reason"]



DIRECT_STATUS = {**STATUS, "service_running": False, "tunnel_up": False, "engine_running": False,
                 "proxy": None, "always_on": False, "lockdown": False}
DIRECT_CHECK = {**CHECK, "exit": {"ip": "203.0.113.7", "timezone": "Asia/Phnom_Penh"},
                "trace_ipv4": {"ip": "203.0.113.7"}, "trace_ipv6": {"ip": "2001:db8::7"}}


def make_direct(config):
    data = json.loads(config.read_text())
    config.write_text(json.dumps({**data, "network": {"mode": "direct", "proxy_id": None}}))


def test_a_direct_account_verifies_the_phone_s_own_internet(account):
    phone, config = account
    make_direct(config)
    phone.replies.update(status=reply(DIRECT_STATUS), check=reply(DIRECT_CHECK))
    assert android_network.network_status("profile_020")["state"] == "direct"
    result = android_network.verify("profile_020")
    assert (result["status"], result["mode"], result["exit_ip"]) == ("verified", "direct", "203.0.113.7")
    phone.replies["check"] = reply({**DIRECT_CHECK, "exit": {"error": "timeout"}})
    assert android_network.verify("profile_020")["status"] == "blocked"


def test_a_direct_account_with_the_kill_switch_on_is_blocked(account):
    phone, config = account
    make_direct(config)
    phone.replies["status"] = reply({**DIRECT_STATUS, "lockdown": True})
    result = android_network.verify("profile_020")
    assert result["status"] == "blocked" and "kill switch" in result["reason"]


def test_automation_opens_a_direct_account_on_the_phone_s_own_time(two_users, account):
    _, config = account
    make_direct(config)
    data = json.loads(config.read_text())
    config.write_text(json.dumps({**data, "android_network": {"status": "verified", "exit_timezone": "Asia/Phnom_Penh"}}))
    two_users.replies.update(status=reply(DIRECT_STATUS), check=reply(DIRECT_CHECK))
    result = android_network.open_account("profile_020", job=True)
    assert result["ready"] is True and result["network"]["status"] == "verified"
    assert two_users.zone == "Asia/Phnom_Penh"


def test_opening_an_account_turns_off_what_could_reveal_the_real_place(two_users, account):
    result = android_network.open_account("profile_020")
    assert two_users.privacy_applied == 1
    assert two_users.media_granted == 1  # accounts set up before the picker's permission get it here
    assert result["privacy"]["location_off"] is True and result["privacy"]["blocking"] is None
    saved = json.loads((android_network.PROFILES_DIR / "profile_020" / "config.json").read_text())
    assert saved["android_privacy"]["facebook_location_blocked"] is True


def test_automation_does_not_open_an_account_while_location_is_still_on(two_users, account):
    two_users.privacy = {**two_users.privacy, "location_off": False}
    result = android_network.open_account("profile_020", job=True)
    assert result["ready"] is False and "Location" in result["reason"]
    # Opening by hand still works, so the user can look at the phone.
    assert android_network.open_account("profile_020")["privacy"]["blocking"]


def test_an_outdated_companion_app_is_updated_while_the_account_opens(two_users, account, monkeypatch):
    from backend.services import android_setup
    phone = two_users
    phone.agent_version = "0.1.0"
    done = []
    for step in ("_companion_app", "_allow_vpn", "_proxy"):
        monkeypatch.setattr(android_setup, step, lambda ctx, step=step: done.append(step))
    monkeypatch.setattr(android_setup, "_kill_switch", lambda ctx: done.append("_kill_switch"))
    opened = android_network.open_account("profile_020", job=True)
    assert done == ["_companion_app", "_allow_vpn", "_proxy"]   # the VPN came back by itself: no user restart
    assert opened["companion"]["updated"] and opened["companion"]["from"] == "0.1.0"
    assert opened["ready"]


@pytest.mark.parametrize("installed, bundled, outdated", [
    ("0.3.2", "0.3.3", True), ("0.3.3", "0.3.3", False), ("0.4.0", "0.3.3", False),
    ("0.2.0-poc", "0.3.3", True), (None, "0.3.3", False), ("0.3.10", "0.3.9", False),
])
def test_only_an_older_companion_app_is_replaced(installed, bundled, outdated):
    from backend.services import android_setup
    assert android_setup.companion_outdated(installed, bundled) is outdated


def test_the_update_waits_while_another_account_runs_on_the_phone(two_users, monkeypatch):
    """The app's code is shared by the phone's users: an update would drop the other account's VPN."""
    from backend.services import android_setup
    two_users.agent_version = "0.1.0"
    two_users.running = {0, 11, 13}
    two_users.users = lambda serial: [adb_client.AndroidUser(uid, str(uid), 0, uid in two_users.running) for uid in (0, 11, 13)]
    monkeypatch.setattr(android_setup, "_companion_app", lambda ctx: (_ for _ in ()).throw(AssertionError("no install")))
    result = android_setup.update_companion_if_outdated("profile_020", two_users)
    assert not result["updated"] and "other accounts are running" in result["waiting"]


def test_a_vpn_that_does_not_come_back_restarts_the_user_and_the_account_is_shown_again(two_users, account, monkeypatch):
    from backend.services import android_setup
    two_users.agent_version = "0.1.0"
    for step in ("_companion_app", "_allow_vpn", "_proxy"):
        monkeypatch.setattr(android_setup, step, lambda ctx: None)
    monkeypatch.setattr(android_setup, "COMPANION_BACK_S", 0)
    monkeypatch.setattr(android_setup, "_kill_switch_on", lambda status: False)
    restarts = []
    monkeypatch.setattr(android_setup, "_kill_switch", lambda ctx: restarts.append(ctx.user_id))
    switches = []
    real_switch = android_devices.switch_and_wait
    monkeypatch.setattr(android_devices, "switch_and_wait",
                        lambda *a, **k: switches.append(a[2]) or real_switch(*a, **k))
    opened = android_network.open_account("profile_020", job=True)
    assert restarts == [11] and switches == [11, 11]   # shown again after the restart
    assert opened["companion"]["restarted_user"] and opened["ready"]


def test_a_failed_update_keeps_the_old_app_and_the_open_goes_on(two_users, account, monkeypatch):
    from backend.services import android_setup
    two_users.agent_version = "0.1.0"
    monkeypatch.setattr(android_setup, "_companion_app",
                        lambda ctx: (_ for _ in ()).throw(android_setup.StepFailed("Android refused the install")))
    opened = android_network.open_account("profile_020", job=True)
    assert opened["companion"]["error"] == "Android refused the install" and opened["ready"]
