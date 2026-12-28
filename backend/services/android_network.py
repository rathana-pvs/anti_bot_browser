"""A phone account's network: reads the companion app in its Android user and verifies, from
inside that user, that traffic leaves through the account's reserved proxy.

An account created without a proxy is Direct: it uses the phone's own internet, with no VPN and
no kill switch. An account with a proxy always runs behind the kill switch.

Only a passing check marks the account verified. The companion app is installed and configured
by `android_setup`.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

from backend.config import PROFILES_DIR
from backend.services import android_devices, proxy_address, proxy_service
from backend.services.adb_client import AdbClient, AdbError
from backend.services.android_agent import (  # noqa: F401  (re-exported)
    AGENT_AUTHORITY, AGENT_PACKAGE, AgentRefused, agent_call, parse_agent_reply,
)
from backend.services.android_devices import ANDROID_RUNTIME, CONTROL_USER_ID, DeviceNotFound, _client
from backend.services.profile_service import utc_now
from backend.stores import accounts as account_store

STATUS_TIMEOUT_S = 15.0
# The check makes HTTPS requests through the proxy; about 17 s on a Pixel 10 Pro XL.
CHECK_TIMEOUT_S = 60.0
# After a user starts, its VPN comes up in seconds, but Android re-validates Private DNS for
# 30-90 s (measured on a Pixel 10 Pro XL), so the first checks can fail to resolve names.
OPEN_VERIFY_TIMEOUT_S = 150.0
OPEN_RETRY_S = 10.0
_write_lock = threading.Lock()


def _account(profile_id: str) -> tuple[dict, dict, dict | None]:
    """The profile config, its phone runtime, and its reserved pool proxy."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile_id):
        raise DeviceNotFound("Account not found")
    try:
        config = account_store.read(PROFILES_DIR / profile_id)
    except (OSError, ValueError) as exc:
        raise DeviceNotFound("Account not found") from exc
    runtime = config.get("runtime") or {}
    if runtime.get("kind") != ANDROID_RUNTIME:
        raise ValueError("This account is not on a phone.")
    detached = android_devices.detached_reason(runtime)
    if detached:
        raise ValueError(detached)
    runtime = {**runtime, "device_serial": android_devices.canonical_serial(runtime["device_serial"])}
    proxy_id = (config.get("network") or {}).get("proxy_id")
    proxy = next((p for p in proxy_service.load_proxy_pool() if p.get("id") == proxy_id), None) if proxy_id else None
    return config, runtime, proxy


def is_direct(config: dict) -> bool:
    """The account was created without a proxy, so it uses the phone's own internet."""
    return (config.get("network") or {}).get("mode") == "direct"


def evaluate_status(status: dict, proxy: dict | None, direct: bool = False) -> tuple[str, str | None]:
    """(state, reason) from the companion app's status. "tunnel_on" (or "direct") means set up
    but not yet verified."""
    if direct:
        if status.get("lockdown"):
            return "blocked", ("The kill switch is on for this user, which blocks its internet without a proxy. "
                               "Run setup again, or choose a proxy for this account.")
        return "direct", None
    if not proxy:
        return "no_proxy", "This account has no proxy reserved."
    if not status.get("service_running") or not status.get("tunnel_up") or not status.get("engine_running"):
        return "blocked", status.get("last_error") or "The companion app's tunnel is not running."
    expected = f"{proxy.get('host')}:{proxy.get('port')}"
    phone_host, _, phone_port = str(status.get("proxy") or "").rpartition(":")
    # A host-name proxy runs on the phone by the IP it looks up to (proxy_address).
    if not (phone_port == str(proxy.get("port")) and proxy_address.same_host(proxy.get("host"), phone_host)):
        return "blocked", f"The phone uses proxy {status.get('proxy') or 'none'}, not this account's {expected}."
    if not status.get("always_on") or not status.get("lockdown"):
        return "blocked", "Always-on VPN or its lockdown (kill switch) is off, so traffic could leave without the proxy."
    return "tunnel_on", None


def evaluate_check(check: dict, proxy: dict) -> tuple[str, str | None]:
    """Verified only when every measured address is the proxy's exit and IPv6 does not get out."""
    expected = proxy.get("exit_ip") or proxy.get("host")
    exit_ip = (check.get("exit") or {}).get("ip")
    if not exit_ip:
        return "blocked", f"The exit IP could not be measured: {(check.get('exit') or {}).get('error') or 'no reply'}."
    if exit_ip != expected:
        if not proxy.get("exit_ip"):
            return "blocked", (f"Traffic leaves from {exit_ip}, but this proxy's exit IP isn't known yet. "
                               "Check its location on the Proxies page, then verify again.")
        return "blocked", f"Traffic leaves from {exit_ip}, not the proxy's exit {expected}."
    trace = (check.get("trace_ipv4") or {}).get("ip")
    if trace and trace != exit_ip:
        return "blocked", f"A second check left from {trace}, not {exit_ip}."
    if (check.get("trace_ipv6") or {}).get("ip"):
        return "blocked", "IPv6 traffic gets out around the proxy."
    return "verified", None


def _recheck_moved_exit(check: dict, proxy: dict, state: str, reason: str | None) -> tuple[str, str | None]:
    """An ISP proxy's port can be given a new exit IP between checks (Decodo, December 2026: three phones on one
    port all left from 66.93.238.212, hours after the pool saw 198.145.170.160). The proxy's exit is looked up again
    from this PC (the quick check, a couple of seconds; only on a mismatch); only when the PC sees the very IP the phone saw is the phone's traffic known to go through it. A move
    to another timezone is a trip: every account on the proxy rests as after a proxy change ("travelling"), and
    this open waits, as the phone's time was set to the old place before the check."""
    phone_exit = (check.get("exit") or {}).get("ip")
    if not phone_exit or not proxy.get("exit_ip") or phone_exit == proxy.get("exit_ip") or not proxy.get("id"):
        return state, reason
    from backend.services import proxy_check
    try:
        fresh = proxy_check.refresh_exit(proxy["id"])  # the quick check: no speed test
    except Exception:
        return state, reason
    if not fresh or fresh.get("exit_ip") != phone_exit:
        return state, reason
    if fresh.get("timezone") != proxy.get("timezone"):
        hours = _start_travel(proxy, fresh)
        return "travelling", (f"This proxy's exit moved to {phone_exit} in {fresh.get('timezone') or 'an unknown timezone'}: "
                              f"the account is travelling there and rests about {hours:g} h before anything runs.")
    proxy.update(fresh)
    return evaluate_check(check, proxy)


_PLACE_KEYS = ("city", "region", "country_code", "timezone")


def _start_travel(before: dict, after: dict) -> float:
    """The rest after a proxy change, started for every account on the proxy whose exit moved from `before` to
    `after` (pool entries): each waits as long as a person would need for the trip. Returns the longest rest, hours."""
    from datetime import datetime, timezone
    from backend.services import account_activity, account_hold
    now = datetime.now(timezone.utc)
    old, new = ({key: place.get(key) for key in _PLACE_KEYS} for place in (before, after))
    longest = 0.0
    for profile_id in dict.fromkeys([*(after.get("profile_ids") or before.get("profile_ids") or []),
                                     *([after["profile_id"]] if after.get("profile_id") else [])]):
        profile_dir = PROFILES_DIR / str(profile_id)
        with _write_lock:
            try:
                config = account_store.read(profile_dir)
            except (OSError, ValueError):
                continue
            if (config.get("network") or {}).get("proxy_id") != before.get("id"):
                continue  # the pool's list can lag behind a reassignment
            account_hold.note_proxy_change(config, now, old, new, account_activity.last_active(profile_id, config, now))
            account_store.write(profile_dir, config)
        restart = (config.get("account") or {}).get("proxy_restart") or {}
        longest = max(longest, float(restart.get("rest_hours") or restart.get("travel_hours") or 0))
    return round(longest, 1)


def evaluate_direct_check(check: dict) -> tuple[str, str | None]:
    """A Direct account needs only to reach the internet; its exit is the phone's own IP."""
    if not (check.get("exit") or {}).get("ip"):
        return "blocked", f"The phone couldn't reach the internet: {(check.get('exit') or {}).get('error') or 'no reply'}."
    return "verified", None


def network_status(profile_id: str) -> dict:
    """Quick read of the companion app (under a second). Nothing is saved."""
    config, runtime, proxy = _account(profile_id)
    client = _client()
    try:
        status = agent_call(client, runtime["device_serial"], runtime["android_user_id"], "status", STATUS_TIMEOUT_S)
    except AdbError as exc:
        return {"state": "not_set_up", "reason": str(exc), "agent": None}
    android_devices.save_agent_status(runtime["device_serial"], runtime["android_user_id"], status)
    state, reason = evaluate_status(status, proxy, is_direct(config))
    return {"state": state, "reason": reason, "agent": _safe_status(status)}


def verify(profile_id: str) -> dict:
    """Runs the companion app's check inside the account's Android user and saves the result."""
    config, runtime, proxy = _account(profile_id)
    client = _client()
    serial, user_id = runtime["device_serial"], runtime["android_user_id"]
    direct = is_direct(config)
    result: dict[str, Any] = {"checked_at": utc_now(), "exit_ip": None, "exit_timezone": None,
                              "mode": "direct" if direct else "proxy"}
    try:
        status = agent_call(client, serial, user_id, "status", STATUS_TIMEOUT_S)
        android_devices.save_agent_status(serial, user_id, status)
        state, reason = evaluate_status(status, proxy, direct)
        result["agent_version"] = status.get("version")
        if state in ("tunnel_on", "direct"):
            check = agent_call(client, serial, user_id, "check", CHECK_TIMEOUT_S)
            exit_info = check.get("exit") or {}
            result.update(exit_ip=exit_info.get("ip"), exit_timezone=exit_info.get("timezone"))
            state, reason = evaluate_direct_check(check) if direct else evaluate_check(check, proxy)
            if not direct and state == "blocked":
                state, reason = _recheck_moved_exit(check, proxy, state, reason)
    except AdbError as exc:
        state, reason = "not_set_up", str(exc)
    result.update(status=state, reason=reason)
    _save(profile_id, result)
    return result


def open_account(profile_id: str, job: bool = False, progress: Callable[[str], None] | None = None) -> dict:
    """Shows the account's Android user on screen and checks its proxy before anything uses it.

    The phone's time is set to this account's proxy. With one account at a time (the default),
    the phone's other users are stopped so no other account runs on the wrong time.
    The target is switched to first because Android cannot stop the user on screen. `job` is set by
    the queued job that holds the phone. `progress` hears each step as it starts.
    """
    config, runtime, proxy = _account(profile_id)
    serial, user_id = runtime["device_serial"], runtime["android_user_id"]

    def report(message: str) -> None:  # another viewer waiting on this switch sees the same steps
        android_devices.note_step(serial, message)
        if progress:
            progress(message)
    language = ((config or {}).get("requested_environment") or {}).get("language") or "en-US"
    direct = is_direct(config)
    if job and not proxy and not direct:
        # Automation never reaches Facebook through the phone's own internet: that is this PC's
        # real IP and location.
        return {"ready": False, "reason": "This account has no proxy, so it would use the phone's own internet. Choose a proxy for it first.",
                "switch": None, "stopped_users": [], "timezone_set": None, "network": None}
    if proxy and not proxy.get("timezone"):
        raise ValueError("This account's proxy timezone is unknown. Check its location on the Proxies page first.")
    isolate = android_devices.one_account_at_a_time(serial)
    client = _client()
    stopped: list[int] = []
    zone_set = None
    with android_devices.phone_lock(serial, job=job):
        expected_serial = runtime.get("android_user_serial")
        if expected_serial is None or client.user_serials(serial).get(user_id) != expected_serial:
            raise DeviceNotFound("This account's Android user could not be verified. Scan the phone and review the account binding.")
        # The phone's switcher may have been turned back on in Settings; opening hides it again.
        if android_devices.switch_from_app_only(serial) and client.user_switcher_enabled(serial) is not False:
            client.set_user_switcher(serial, False)
        switch = android_devices.switch_and_wait(client, serial, user_id, progress)
        if not switch["ready"]:
            return {"ready": False, "reason": switch["reason"], "switch": switch,
                    "stopped_users": stopped, "timezone_set": zone_set, "network": None}
        if isolate:
            report("Stopping the phone’s other accounts…")
            for user in client.users(serial):
                if user.running and user.user_id not in (CONTROL_USER_ID, user_id):
                    client.stop_user(serial, user.user_id)
                    stopped.append(user.user_id)
        # An older companion app is replaced here, before the proxy check uses it.
        from backend.services import android_setup  # it imports this module
        companion = android_setup.update_companion_if_outdated(profile_id, client, report)
        if companion.get("restarted_user"):
            switch = android_devices.switch_and_wait(client, serial, user_id, progress)
            if not switch["ready"]:
                return {"ready": False, "reason": switch["reason"], "switch": switch, "stopped_users": stopped,
                        "timezone_set": zone_set, "network": None, "companion": companion}
        # A Direct account is where the phone is: the zone its own internet measured, else this PC's.
        zone = (proxy or {}).get("timezone") or (_direct_zone(config) if direct else None)
        if zone:
            phone = client.timezone_state(serial)
            if phone["zone"] != zone or phone["auto"] is not False:
                report(f"Setting the phone’s time to {zone}…")
                # The timezone belongs to the phone, so side-by-side accounts must agree.
                android_devices.set_timezone(serial, zone, client=client)
                zone_set = zone
        from backend.services.account_activity import note_active
        note_active(profile_id)
        report("Turning off location and other privacy settings…")
        privacy = apply_privacy(profile_id, client, serial, user_id, language)
        try:  # an account set up before a permission joined the list gets it here
            client.grant_media(serial, user_id)
        except AdbError:
            pass  # posting reports a picker that stays closed on its own
        from backend.services import android_ownership  # it imports this module
        if config.get(android_ownership.DETAILS_PENDING):
            # A rename or folder move made while this user was stopped: its companion app answers now.
            try:
                android_ownership.try_sync_details(profile_id)
            except Exception:
                pass  # a folder never stops a job; it stays marked and the next open tries again
        if job and privacy["blocking"]:
            # Fail closed: automation never runs Facebook while it could still learn the real location.
            return {"ready": False, "reason": privacy["blocking"], "switch": switch, "stopped_users": stopped,
                    "timezone_set": zone_set, "network": None, "privacy": privacy}
        if proxy or direct:
            report("Checking the account’s proxy…" if proxy else "Checking the phone’s internet…")
        network = _verify_until_ready(profile_id, report) if proxy or direct else {"status": "no_proxy", "reason": None}
    ready = network["status"] in ("verified", "no_proxy")
    return {"ready": ready, "reason": None if ready else network.get("reason"), "switch": switch,
            "companion": companion,
            "travelling": network["status"] == "travelling",
            "stopped_users": stopped, "timezone_set": zone_set, "network": network, "privacy": privacy}


def _direct_zone(config: dict) -> str | None:
    from backend.config import get_host_timezone
    measured = (config.get("android_network") or {}).get("exit_timezone")
    return measured or get_host_timezone()


def apply_privacy(profile_id: str, client, serial: str, user_id: int, language: str = "en-US") -> dict:
    """Turns off what could tell Facebook the phone's real place, reads it back and saves the
    result on the account for the phone page. `blocking` says why automation must not run."""
    try:
        client.apply_privacy(serial, user_id, language)
        state = client.privacy_state(serial, user_id, language)
    except (AdbError, ValueError) as exc:
        state = {"location_off": None, "facebook_location_blocked": None, "scanning_off": None,
                 "mobile_data_off": None, "sim_present": None, "sim_country": None, "language": None,
                 "error": str(exc)[:200]}
    if state.get("location_off") is not True:
        blocking = "Location could not be turned off on the phone for this account."
    elif state.get("facebook_location_blocked") is not True:
        blocking = "Facebook's location access could not be blocked on the phone."
    else:
        blocking = None
    state = {**state, "checked_at": utc_now(), "blocking": blocking}
    profile_dir = PROFILES_DIR / profile_id
    try:
        with _write_lock:
            config = account_store.read(profile_dir)
            config["android_privacy"] = {k: v for k, v in state.items()}
            account_store.write(profile_dir, config)
    except (OSError, ValueError):
        pass
    return state


def _verify_until_ready(profile_id: str, report: Callable[[str], None] = lambda _message: None) -> dict:
    """Retries only while the user's VPN or DNS is still coming up; a wrong setup fails at once."""
    started = time.monotonic()
    deadline = time.monotonic() + OPEN_VERIFY_TIMEOUT_S
    while True:
        result = verify(profile_id)
        reason = result.get("reason") or ""
        starting = result["status"] == "not_set_up" or (
            result["status"] == "blocked" and ("could not be measured" in reason or "not running" in reason))
        if not starting or time.monotonic() >= deadline:
            return result
        waited = int(time.monotonic() - started)
        report(f"Waiting for the account’s proxy to connect… ({waited} s of up to {int(OPEN_VERIFY_TIMEOUT_S)} s)")
        time.sleep(OPEN_RETRY_S)


def _safe_status(status: dict) -> dict:
    keys = ("version", "service_running", "tunnel_up", "engine_running", "proxy", "always_on", "lockdown", "last_error")
    return {key: status.get(key) for key in keys}


def _save(profile_id: str, result: dict) -> None:
    profile_dir = PROFILES_DIR / profile_id
    with _write_lock:
        config = account_store.read(profile_dir)
        config["android_network"] = result
        account_store.write(profile_dir, config)
