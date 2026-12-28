"""Updates the companion (VPN) app on every connected phone to the bundled version, one phone at a time.

Phones also update by themselves when an account opens (`android_setup.update_companion_if_outdated`);
this does all connected phones now. It runs against the installed app's runtime, so the version it
installs is the one bundled there (`backend/vendor/android-agent`, after Install/update runtime).

Each phone is held with the app's own job reservation (with this process attached), so no queued post,
warm-up or live control starts on it meanwhile; a phone that is busy, rooted or offline is skipped and can
be run again later. The app's code is shared by the phone's users, so one install in one account's user
updates them all. No Facebook is opened, no account is marked active (accounts resting after a proxy
change keep resting), and proxies, Always-on VPN and the kill switch are left as they are: they survive
an update, and each running user's VPN is only checked to come back.

    cd ~/.local/share/com.isolatedbrowser.manager/runtime
    PYTHONPATH=. automation/venv/bin/python /path/to/android-agent/tools/update_companion_all.py --dry-run
    PYTHONPATH=. automation/venv/bin/python /path/to/android-agent/tools/update_companion_all.py [--only SERIAL]

First used December 2026 for 0.3.2 -> 0.3.3: about 13 s per phone.
"""
import argparse
import os
import sys
import time

import psutil

from backend.config import PROFILES_DIR
from backend.services import android_devices, android_setup
from backend.services.adb_client import AdbError
from backend.services.android_devices import CONTROL_USER_ID, _client
from backend.services.android_network import AGENT_PACKAGE, AgentRefused, STATUS_TIMEOUT_S, agent_call
from backend.stores import accounts as account_store

from backend.core.resources import phone_reservations as reservations

HOLDER = "maintenance:companion_update"

# A reservation another process holds always counts as live here. The app's own settle step drops an
# "auto" one that has no process yet (a job still opening its account); from outside the backend that
# took a phone from a starting job (Caroline Thompson, December 2026). This tool only ever waits.
_own_settle = reservations._settle
reservations._settle = lambda key: (reservations._load().get(key) if (reservations._load().get(key) or {}).get("run_id")
                                    not in (None, reservations.RUN_ID) else _own_settle(key))


def hold(serial: str) -> bool:
    """A queued job's hold, written with this process already attached, so the app never sees it as stale."""
    if android_devices.phone_connected_now(serial) is False:
        return False
    try:
        android_devices.ensure_not_rooted(serial)
    except android_devices.PhoneRooted:
        return False
    with android_devices._store_lock, reservations._locked():
        if android_devices._switching(serial):
            return False
        _, current = reservations._find(serial)
        if current is not None:
            return False
        record = {"phone": reservations._resolve(serial), "holder": HOLDER, "profile_id": None,
                  "attempt_id": None, "recovery": reservations.AUTO, "state": reservations.ACTIVE,
                  "run_id": reservations.RUN_ID, "acquired_at": reservations._now(),
                  "pid": os.getpid(), "pid_started": psutil.Process().create_time()}
        reservations._load()[record["phone"]] = record
        reservations._save()
        return True
BACK_S = 45


def phone_accounts(serial: str) -> list[tuple[str, int, dict]]:
    found = []
    for path in PROFILES_DIR.iterdir():
        try:
            config = account_store.read(path)
        except (OSError, ValueError):
            continue
        runtime = config.get("runtime") or {}
        if runtime.get("kind") == "android_user" and android_devices.canonical_serial(runtime.get("device_serial") or "") == serial:
            found.append((path.name, int(runtime["android_user_id"]), config))
    return found


def travelling(config: dict) -> bool:
    from datetime import datetime, timezone
    from backend.services import account_hold
    return bool(account_hold.travelling_until(config, datetime.now(timezone.utc)))


def update(serial: str, bundled: str, dry_run: bool) -> str:
    client = _client()
    installed = client.package_version(serial, AGENT_PACKAGE)
    if not android_setup.companion_outdated(installed, bundled):
        return f"already {installed}"
    accounts = phone_accounts(serial)
    have_agent = client.installed_users(serial, AGENT_PACKAGE) or set()
    candidates = [(pid, uid, cfg) for pid, uid, cfg in accounts if uid in have_agent and uid != CONTROL_USER_ID]
    if not candidates:
        return f"skipped: no account user with the companion app ({installed})"
    if dry_run:
        return f"would update {installed} -> {bundled} through user {candidates[0][1]}"
    if not hold(serial):
        return "skipped: busy, rooted or offline; run again later"
    try:
        current = client.current_user(serial)
        # The user on screen first (no switch needed); else one not resting after a proxy change, in case
        # Android wants the user shown for its install check.
        candidates.sort(key=lambda item: (item[1] != current, travelling(item[2])))
        profile_id, user_id, _ = candidates[0]
        running = [user.user_id for user in client.users(serial) if user.running and user.user_id != CONTROL_USER_ID]
        ctx = android_setup._Context(profile_id, client)
        android_setup._install_agent(ctx)
        now = client.package_version(serial, AGENT_PACKAGE)
        if now != bundled:
            return f"FAILED: still {now} after the install"
        notes = []
        for uid in running:  # each running user's VPN comes back on its own; checked, never forced
            deadline = time.monotonic() + BACK_S
            while True:
                try:
                    status = agent_call(client, serial, uid, "status", STATUS_TIMEOUT_S)
                    if status.get("version") == bundled and status.get("service_running") and status.get("lockdown"):
                        notes.append(f"user {uid} VPN back")
                        break
                except (AdbError, AgentRefused):
                    pass
                if time.monotonic() >= deadline:
                    notes.append(f"user {uid} VPN NOT back yet")
                    break
                time.sleep(2)
        return f"updated {installed} -> {now} via user {user_id}" + (f"; {', '.join(notes)}" if notes else "")
    except (android_setup.StepFailed, AdbError, AgentRefused, ValueError) as exc:
        return f"FAILED: {exc}"
    finally:
        android_devices.release_job(serial, HOLDER)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    bundled = android_setup.bundled_agent()["version_name"]
    serials = sorted({android_devices.canonical_serial(d["serial"]) for d in _client().devices() if d.get("state") == "device"})
    if args.only:
        serials = [s for s in serials if s == android_devices.canonical_serial(args.only)]
    print(f"bundled {bundled}; phones connected: {len(serials)}", flush=True)
    for serial in serials:
        try:
            result = update(serial, bundled, args.dry_run)
        except Exception as exc:  # one phone's surprise never stops the others
            result = f"FAILED: {type(exc).__name__}: {exc}"
        print(f"{serial}: {result}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
