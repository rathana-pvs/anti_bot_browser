"""Thin ADB wrapper for physical Android phones.

Parsers are pure functions so they can be tested with recorded output. Every
command runs against one explicit serial; nothing here talks to "the" device.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass

SERIAL_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")
FACEBOOK_PACKAGE = "com.facebook.katana"
# Facebook's photo access. Without images and video it drops a shared photo and opens its feed instead
# of the composer. Its reel picker also asks for the "selected photos" one: refused once, Android
# answers every later "Allow access" tap with no, so the picker never shows its grid.
MEDIA_PERMISSIONS = ("android.permission.READ_MEDIA_IMAGES", "android.permission.READ_MEDIA_VIDEO",
                     "android.permission.READ_MEDIA_VISUAL_USER_SELECTED")
DEFAULT_TIMEOUT = 15.0

_USER_RE = re.compile(r"UserInfo\{(\d+):(.*):([0-9a-fA-F]+)\}(\s+running)?")
_USER_SERIAL_RE = re.compile(r"UserInfo\{(\d+):.*?\}\s+serialNo=(\d+)")
_WIFI_ENDPOINT_RE = re.compile(r"adb-([A-Za-z0-9]+)-[A-Za-z0-9]+\._adb-tls-connect\._tcp\.?")


class AdbError(RuntimeError):
    pass


class AdbUnavailable(AdbError):
    pass


@dataclass(frozen=True)
class AndroidUser:
    user_id: int
    name: str
    flags: int
    running: bool


def adb_path() -> str | None:
    configured = os.environ.get("ADB_PATH")
    if configured:
        return configured if os.path.isfile(configured) else None
    return shutil.which("adb")


def validate_serial(serial: str) -> str:
    if not SERIAL_RE.fullmatch(serial or ""):
        raise ValueError("Invalid device serial")
    return serial


def parse_devices(output: str) -> list[dict]:
    """Parse `adb devices -l`. State is device, unauthorized, offline, etc."""
    devices = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2 or not SERIAL_RE.fullmatch(parts[0]):
            continue
        details = dict(part.split(":", 1) for part in parts[2:] if ":" in part)
        devices.append({
            "serial": parts[0],
            "state": parts[1],
            "connection": "usb" if "usb" in details else ("wifi" if ":" in parts[0] else "unknown"),
            "model": (details.get("model") or "").replace("_", " ") or None,
            "transport_id": details.get("transport_id") if (details.get("transport_id") or "").isdigit() else None,
        })
    return devices


def parse_users(output: str) -> list[AndroidUser]:
    users = []
    for match in _USER_RE.finditer(output):
        users.append(AndroidUser(
            user_id=int(match.group(1)), name=match.group(2),
            flags=int(match.group(3), 16), running=bool(match.group(4)),
        ))
    return users


def parse_user_serials(dumpsys_user: str) -> dict[int, int]:
    return {int(uid): int(serial) for uid, serial in _USER_SERIAL_RE.findall(dumpsys_user)}


def parse_package_installed(output: str, package: str) -> bool:
    return any(line.strip() == f"package:{package}" for line in output.splitlines())


_USER_INSTALL = re.compile(r"^\s+User (\d+):.*\binstalled=(true|false)\b")


def parse_installed_users(dumpsys_package: str) -> set[int] | None:
    """Users that have the package, from one `dumpsys package <name>`; None when the output is not
    understood. Each user is listed more than once; its first line counts."""
    if "Unable to find package" in dumpsys_package:
        return set()
    seen: dict[int, bool] = {}
    for line in dumpsys_package.splitlines():
        match = _USER_INSTALL.match(line)
        if match:
            seen.setdefault(int(match.group(1)), match.group(2) == "true")
    return {user for user, installed in seen.items() if installed} if seen else None


def parse_version_name(dumpsys_package: str) -> str | None:
    match = re.search(r"versionName=(\S+)", dumpsys_package)
    return match.group(1) if match else None


def parse_battery(output: str) -> dict:
    values = {}
    for line in output.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            values[key.strip().casefold()] = value.strip()
    level = values.get("level")
    temperature = values.get("temperature")
    charging = any(values.get(key) == "true" for key in ("ac powered", "usb powered", "wireless powered"))
    return {
        "level": int(level) if level and level.isdigit() else None,
        "temperature_c": int(temperature) / 10 if temperature and temperature.lstrip("-").isdigit() else None,
        "charging": charging,
    }


def parse_free_storage_mb(df_output: str) -> int | None:
    lines = [line for line in df_output.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    parts = lines[-1].split()
    if len(parts) < 4 or not parts[3].isdigit():
        return None
    return int(parts[3]) // 1024


def parse_total_storage_mb(df_output: str) -> int | None:
    lines = [line for line in df_output.splitlines() if line.strip()]
    parts = lines[-1].split() if len(lines) >= 2 else []
    return int(parts[1]) // 1024 if len(parts) >= 2 and parts[1].isdigit() else None


def parse_memory(meminfo: str) -> dict | None:
    """RAM in use, counted like the PC: total minus what Android reports as available."""
    values = {}
    for line in meminfo.splitlines():
        match = re.match(r"(MemTotal|MemAvailable):\s+(\d+)\s*kB", line.strip())
        if match:
            values[match.group(1)] = int(match.group(2)) // 1024
    if "MemTotal" not in values or "MemAvailable" not in values:
        return None
    return {"used_mb": values["MemTotal"] - values["MemAvailable"], "total_mb": values["MemTotal"]}


def parse_cpu_percent(top_output: str) -> int | None:
    """Share of all cores in use, from toybox top's summary line, e.g. `800%cpu ... 622%idle`."""
    match = re.search(r"(\d+)%cpu\b.*?(\d+)%idle", top_output)
    if not match or int(match.group(1)) <= 0:
        return None
    total, idle = int(match.group(1)), int(match.group(2))
    return max(0, min(100, round((total - idle) * 100 / total)))


def parse_timezone_state(output: str) -> dict:
    """`getprop persist.sys.timezone` then `cmd time_zone_detector is_auto_detection_enabled`."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    zone = lines[0] if lines and ("/" in lines[0] or lines[0] == "UTC") else None
    auto = {"true": True, "false": False}.get(lines[1].casefold()) if len(lines) > 1 else None
    return {"zone": zone, "auto": auto}


LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Z]{2})?$")
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")


def validate_package(package: str) -> str:
    if not PACKAGE_RE.fullmatch(package or ""):
        raise ValueError("Invalid Android package name")
    return package
LOCATION_OPS = ("COARSE_LOCATION", "FINE_LOCATION")
LOCATION_PERMISSIONS = ("ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION", "ACCESS_BACKGROUND_LOCATION")


def parse_privacy_state(output: str, language: str) -> dict:
    """`key=value` lines from AdbClient.privacy_state. None means the phone gave no answer."""
    values = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    flag = lambda key: {"true": True, "false": False}.get(values.get(key, "").casefold())
    zero_one = lambda key: {"0": False, "1": True}.get(values.get(key, ""))
    ops = [values.get(f"op_{op}", "") for op in LOCATION_OPS]
    if not all(ops):
        blocked = None
    elif any("unknown package" in op.casefold() for op in ops):
        blocked = True  # Facebook is not installed for this user, so it cannot ask for a location.
    else:
        blocked = all(any(mode in op.casefold() for mode in (": ignore", ": deny", ": errored")) for op in ops)
    location = flag("location")
    scans = [zero_one("wifi_scan"), zero_one("ble_scan")]
    data = zero_one("mobile_data")
    states = [part.strip().upper() for part in values.get("sim_state", "").split(",") if part.strip()]
    sim_present = any(state in ("LOADED", "READY", "PIN_REQUIRED", "PUK_REQUIRED", "NETWORK_LOCKED") for state in states)
    countries = [part.strip().upper() for part in values.get("sim_country", "").split(",") if part.strip()]
    locales = values.get("app_locales", "")
    wanted = language.replace("-", "_")
    return {
        "location_off": None if location is None else not location,
        "facebook_location_blocked": blocked,
        "scanning_off": None if None in scans else not any(scans),
        # No setting means mobile data was never turned on.
        "mobile_data_off": True if data is None else not data,
        "sim_present": sim_present,
        "sim_country": next((c for c in countries if c), None) if sim_present else None,
        "language": language if (wanted in locales or language in locales) else None,
    }


def parse_switch_flag(output: str) -> bool | None:
    return {"1": True, "0": False}.get(output.strip())


def parse_screen_awake(dumpsys_power: str) -> bool | None:
    """Screen state from `dumpsys power`; None when the format is not recognised.

    Android 17 prints `mWakefulness=Awake` globally and `mWakefulness=1` per
    display group; the named value wins, and 1 is WAKEFULNESS_AWAKE.
    """
    values = re.findall(r"mWakefulness=(\w+)", dumpsys_power)
    named = [value for value in values if not value.isdigit()]
    if named:
        return named[0] == "Awake"
    if values:
        return values[0] == "1"
    match = re.search(r"Display Power: state=(\w+)", dumpsys_power)
    return match.group(1) == "ON" if match else None


def parse_lock_screen_showing(output: str) -> bool | None:
    """Lock screen state from the keyguard lines of `dumpsys activity`/`window`.

    `mKeyguardShowing` (activity KeyguardController) wins; the window policy
    flags are a fallback for ROMs that do not print it. None when neither appears.
    """
    primary = re.findall(r"mKeyguardShowing=(true|false)", output)
    if primary:
        return "true" in primary
    fallback = re.findall(r"(?:isKeyguardShowing|mShowingLockscreen|mDreamingLockscreen|isStatusBarKeyguard)=(true|false)", output)
    return "true" in fallback if fallback else None


def parse_created_user(output: str) -> int | None:
    """`pm create-user` prints e.g. `Success: created user id 12`."""
    match = re.search(r"created user id (\d+)", output)
    return int(match.group(1)) if match else None


def parse_appop_allowed(output: str) -> bool:
    """`appops get --user N PKG ACTIVATE_VPN` prints e.g. `ACTIVATE_VPN: allow`."""
    return bool(re.search(r"ACTIVATE_VPN:\s*allow\b", output))


def parse_focused_window(dumpsys_window: str) -> str | None:
    """`com.facebook.katana/...ComposerActivity` from `mCurrentFocus=Window{... u11 NAME}`."""
    match = re.search(r"mCurrentFocus=Window\{[^}]*?\s(\S+)\}", dumpsys_window)
    return match.group(1) if match else None


def parse_permission_state(dumpsys_package: str, user_id: int, permission: str) -> tuple[bool, set[str]] | None:
    """(granted, flags) of a runtime permission in one user's section of `dumpsys package`."""
    section = re.split(r"^\s*User (\d+):", dumpsys_package, flags=re.M)
    for index in range(1, len(section) - 1, 2):
        if int(section[index]) != int(user_id):
            continue
        found = re.search(rf"{re.escape(permission)}: granted=(true|false)(?:, flags=\[([^\]]*)\])?", section[index + 1])
        if found:
            return found.group(1) == "true", set((found.group(2) or "").replace("|", " ").split())
    return None


def parse_int(output: str) -> int | None:
    match = re.search(r"(-?\d+)", output)
    return int(match.group(1)) if match else None


def wifi_endpoint_serial(endpoint: str) -> str | None:
    """The phone's own serial from a wireless debugging name, e.g. `adb-SERIAL-abc123._adb-tls-connect._tcp`."""
    match = _WIFI_ENDPOINT_RE.fullmatch(endpoint)
    return match.group(1) if match else None


def canonical_serial(serial: str) -> str:
    """Resolve remembered transport aliases without changing account files."""
    from backend.config import DATA_DIR
    try:
        devices = json.loads((DATA_DIR / "android_devices.json").read_text())["devices"]
        return next((key for key, value in devices.items()
                     if serial == key or serial in value.get("aliases", [])), serial)
    except (OSError, ValueError, KeyError, TypeError):
        return serial


def _describe(args: list[str], limit: int = 160) -> str:
    """The command that failed, without the device serial, short enough for an error line."""
    command = args[2:] if args[:1] in (["-s"], ["-t"]) else args
    text = " ".join(command) or "adb"
    return text if len(text) <= limit else text[:limit - 1] + "…"


# adb names more than one connection with this serial (a phone re-plugged before the old connection
# closed), or a remembered connection id has gone away. Both are cured by listing devices again.
_STALE_TRANSPORT_MARKERS = ("more than one device", "no device with transport id")


class AdbClient:
    def __init__(self, binary: str | None = None, timeout: float = DEFAULT_TIMEOUT):
        self.binary = binary or adb_path()
        self.timeout = timeout
        self._transports = None

    def _run(self, args: list[str], timeout: float | None = None) -> str:
        if args[:1] != ["-s"]:
            return self._execute(args, timeout)
        serial, rest = args[1], args[2:]
        try:
            return self._execute([*self.transport_args(serial), *rest], timeout)
        except AdbUnavailable:
            raise
        except AdbError as exc:
            if not any(marker in str(exc) for marker in _STALE_TRANSPORT_MARKERS):
                raise
            self._transports = None
            return self._execute([*self.transport_args(serial), *rest], timeout)

    def _execute(self, args: list[str], timeout: float | None = None) -> str:
        if not self.binary:
            raise AdbUnavailable("ADB is not installed. Install Android platform-tools and reopen the app.")
        try:
            result = subprocess.run(
                [self.binary, *args], capture_output=True, text=True,
                timeout=timeout or self.timeout, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"ADB timed out: {_describe(args)}") from exc
        except OSError as exc:
            raise AdbUnavailable(f"ADB could not be started: {exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise AdbError(f"{detail} ({_describe(args)})" if detail
                           else f"ADB failed with exit code {result.returncode}: {_describe(args)}")
        return result.stdout

    def shell(self, serial: str, *command: str, timeout: float | None = None) -> str:
        return self._run(["-s", validate_serial(serial), "shell", *command], timeout)

    def devices(self) -> list[dict]:
        """One hardware identity per phone; USB wins when both transports are online."""
        raw = parse_devices(self._run(["devices", "-l"]))
        grouped = {}
        transports = {}
        repeated = {serial for serial in (device["serial"] for device in raw)
                    if sum(other["serial"] == serial for other in raw) > 1}
        for device in raw:
            endpoint = device["serial"]
            # `-s` fails while adb holds two connections under one serial; the connection id is exact.
            device["target"] = (["-t", device["transport_id"]] if endpoint in repeated and device["transport_id"]
                                else ["-s", endpoint])
            identity = canonical_serial(endpoint)
            if identity == endpoint:
                identity = wifi_endpoint_serial(endpoint) or endpoint
            if device["state"] == "device":
                try:
                    value = self._execute([*device["target"], "shell", "getprop", "ro.serialno"]).strip()
                    if value and value.casefold() not in {"unknown", "null"} and SERIAL_RE.fullmatch(value):
                        identity = value
                except AdbError:
                    pass  # An unreadable identity must never merge two phones by model/name.
            group = grouped.setdefault(identity, [])
            group.append(device)
        result = []
        for identity, entries in grouped.items():
            chosen = min(entries, key=lambda entry: (entry["state"] != "device", entry["connection"] != "usb"))
            aliases = sorted({identity, *(entry["serial"] for entry in entries)})
            for alias in aliases:
                transports[alias] = chosen["target"]
            # The connection id changes on every re-plug, so it stays out of what callers keep.
            device = {key: value for key, value in chosen.items() if key not in {"target", "transport_id"}}
            result.append({**device, "serial": identity, "aliases": aliases})
        self._transports = transports
        return result

    def transport_args(self, serial: str) -> list[str]:
        """The adb arguments that pick this phone's live connection: `-s <serial>`, or `-t <id>` while
        adb lists the serial more than once."""
        validate_serial(serial)
        if self._transports is None:
            self.devices()
        return list(self._transports.get(serial, self._transports.get(canonical_serial(serial), ["-s", serial])))

    def properties(self, serial: str) -> dict:
        names = ("ro.product.manufacturer", "ro.product.model", "ro.build.version.release", "ro.build.version.sdk")
        values = [line.strip() for line in self.shell(serial, " ; ".join(f"getprop {name}" for name in names)).splitlines()]
        values += [""] * (len(names) - len(values))
        return {
            "manufacturer": values[0] or None, "model": values[1] or None,
            "android_version": values[2] or None,
            "sdk": int(values[3]) if values[3].isdigit() else None,
        }

    def users(self, serial: str) -> list[AndroidUser]:
        return parse_users(self.shell(serial, "pm", "list", "users"))

    def user_serials(self, serial: str) -> dict[int, int]:
        return parse_user_serials(self.shell(serial, "dumpsys", "user"))

    def current_user(self, serial: str) -> int | None:
        return parse_int(self.shell(serial, "am", "get-current-user"))

    def max_users(self, serial: str) -> int | None:
        return parse_int(self.shell(serial, "pm", "get-max-users"))

    def package_installed(self, serial: str, user_id: int, package: str = FACEBOOK_PACKAGE) -> bool:
        return parse_package_installed(
            self.shell(serial, "pm", "list", "packages", "--user", str(int(user_id)), package), package)

    def installed_users(self, serial: str, package: str) -> set[int] | None:
        """Every user that has the package, in one call; None when it cannot be told."""
        return parse_installed_users(self.shell(serial, "dumpsys", "package", package))

    def package_version(self, serial: str, package: str = FACEBOOK_PACKAGE) -> str | None:
        return parse_version_name(self.shell(serial, "dumpsys", "package", package))

    def battery(self, serial: str) -> dict:
        return parse_battery(self.shell(serial, "dumpsys", "battery"))

    def free_storage_mb(self, serial: str) -> int | None:
        return parse_free_storage_mb(self.shell(serial, "df", "-k", "/data"))

    def total_storage_mb(self, serial: str) -> int | None:
        return parse_total_storage_mb(self.shell(serial, "df", "-k", "/data"))

    def memory(self, serial: str) -> dict | None:
        return parse_memory(self.shell(serial, "cat", "/proc/meminfo"))

    def cpu_percent(self, serial: str) -> int | None:
        return parse_cpu_percent(self.shell(serial, "top", "-b", "-n", "1", "-m", "1"))

    def timezone_state(self, serial: str) -> dict:
        return parse_timezone_state(self.shell(
            serial, "getprop persist.sys.timezone; cmd time_zone_detector is_auto_detection_enabled"))

    def set_timezone(self, serial: str, zone: str) -> None:
        """Phone-wide: every Android user sees the change at once. Automatic detection is
        turned off first, or Android would switch the zone back (verified on Android 17)."""
        self.shell(serial, "cmd", "time_zone_detector", "set_auto_detection_enabled", "false")
        self.shell(serial, "cmd", "alarm", "set-timezone", zone)

    def apply_privacy(self, serial: str, user_id: int, language: str = "en-US",
                      package: str = FACEBOOK_PACKAGE) -> None:
        """Keeps the phone from telling Facebook where it really is: location off for this Android
        user, Facebook's location access taken away, Wi-Fi/Bluetooth scanning (used to guess location)
        and mobile data off phone-wide, and Facebook's own language set. Each step may fail on its
        own; `privacy_state` reads back what took effect."""
        user, package = str(int(user_id)), validate_package(package)
        if not LOCALE_RE.fullmatch(language):
            raise ValueError("Unsupported language")
        steps = [f"cmd location set-location-enabled false --user {user}",
                 *(f"pm revoke --user {user} {package} android.permission.{perm}" for perm in LOCATION_PERMISSIONS),
                 *(f"appops set --user {user} {package} {op} ignore" for op in LOCATION_OPS),
                 "settings put global wifi_scan_always_enabled 0", "settings put global ble_scan_always_enabled 0",
                 "svc data disable", f"cmd locale set-app-locales {package} --user {user} --locales {language}"]
        self.shell(serial, "; ".join(f"{step} >/dev/null 2>&1" for step in steps) + "; true")

    def privacy_state(self, serial: str, user_id: int, language: str = "en-US",
                      package: str = FACEBOOK_PACKAGE) -> dict:
        user, package = str(int(user_id)), validate_package(package)
        one = lambda key, command: f"echo \"{key}=$({command} 2>&1 | tr '\\n' ' ')\""
        script = "; ".join([
            one("location", f"cmd location is-location-enabled --user {user}"),
            *(one(f"op_{op}", f"appops get --user {user} {package} {op}") for op in LOCATION_OPS),
            one("wifi_scan", "settings get global wifi_scan_always_enabled"),
            one("ble_scan", "settings get global ble_scan_always_enabled"),
            one("mobile_data", "settings get global mobile_data"),
            one("sim_state", "getprop gsm.sim.state"),
            one("sim_country", "getprop gsm.sim.operator.iso-country"),
            one("app_locales", f"cmd locale get-app-locales {package} --user {user}"),
        ])
        return parse_privacy_state(self.shell(serial, script), language)

    def user_switcher_enabled(self, serial: str) -> bool | None:
        """Whether the phone shows its own user switcher (Quick Settings, lock screen)."""
        return parse_switch_flag(self.shell(serial, "settings", "get", "global", "user_switcher_enabled"))

    def set_user_switcher(self, serial: str, enabled: bool) -> None:
        """Hiding it removes switching from the phone's UI only; `am switch-user` still works (Android 17)."""
        self.shell(serial, "settings", "put", "global", "user_switcher_enabled", "1" if enabled else "0")

    def create_user(self, serial: str, name: str) -> int:
        output = self.shell(serial, "pm", "create-user", shlex.quote(name), timeout=60)
        user_id = parse_created_user(output)
        if user_id is None:
            raise AdbError(f"The phone did not create the Android user: {output.strip()[:200]}"
                           " (it may have reached the most users it allows; remove an unused Android user first)")
        return user_id

    def package_on_phone(self, serial: str, package: str = FACEBOOK_PACKAGE) -> bool:
        """Installed for any user, so `pm install-existing` can add it to another one."""
        return parse_package_installed(self.shell(serial, "pm", "list", "packages", "-u", package), package)

    def install_apk(self, serial: str, user_id: int, apk: str) -> None:
        self._run(["-s", validate_serial(serial), "install", "--user", str(int(user_id)), "-r", apk], timeout=180)

    def install_existing(self, serial: str, user_id: int, package: str) -> None:
        self.shell(serial, "pm", "install-existing", "--user", str(int(user_id)), package, timeout=60)

    def appop_vpn_allowed(self, serial: str, user_id: int, package: str) -> bool:
        return parse_appop_allowed(self.shell(serial, "appops", "get", "--user", str(int(user_id)), package, "ACTIVATE_VPN"))

    def allow_vpn(self, serial: str, user_id: int, package: str) -> None:
        self.shell(serial, "appops", "set", "--user", str(int(user_id)), package, "ACTIVATE_VPN", "allow")

    def exempt_battery(self, serial: str, package: str) -> None:
        self.shell(serial, "dumpsys", "deviceidle", "whitelist", f"+{package}")

    def setting(self, serial: str, namespace: str, key: str, user_id: int | None = None) -> str | None:
        user = ["--user", str(int(user_id))] if user_id is not None else []
        value = self.shell(serial, "settings", "get", *user, namespace, key).strip()
        return None if value in ("", "null") else value

    def put_setting(self, serial: str, namespace: str, key: str, value: str, user_id: int | None = None) -> None:
        user = ["--user", str(int(user_id))] if user_id is not None else []
        self.shell(serial, "settings", "put", *user, namespace, key, value)

    def grant_permission(self, serial: str, user_id: int, package: str, permission: str) -> None:
        self.shell(serial, "pm", "grant", "--user", str(int(user_id)), package, permission)

    def grant_media(self, serial: str, user_id: int, package: str = FACEBOOK_PACKAGE) -> None:
        """Facebook's photo access (MEDIA_PERMISSIONS) in one Android user. A permission this Android
        version does not have is skipped."""
        user, package = str(int(user_id)), validate_package(package)
        self.shell(serial, "; ".join(f"pm grant --user {user} {package} {perm} >/dev/null 2>&1"
                                     for perm in MEDIA_PERMISSIONS) + "; true")

    def revoke_permission(self, serial: str, user_id: int, package: str, permission: str) -> None:
        self.shell(serial, "pm", "revoke", "--user", str(int(user_id)), package, permission)

    def deny_permission(self, serial: str, user_id: int, package: str, permission: str) -> None:
        """Denied and marked "don't ask again", so the app never shows its prompt."""
        self.revoke_permission(serial, user_id, package, permission)
        self.shell(serial, "pm", "set-permission-flags", "--user", str(int(user_id)), package, permission,
                   "user-set", "user-fixed")

    def permission_state(self, serial: str, user_id: int, package: str, permission: str) -> tuple[bool, set[str]] | None:
        return parse_permission_state(self.shell(serial, "dumpsys", "package", package, timeout=30), user_id, permission)

    def read_file(self, serial: str, path: str) -> str | None:
        """None when the file does not exist."""
        output = self.shell(serial, f"cat {shlex.quote(path)} 2>/dev/null || echo __missing__")
        return None if output.strip() == "__missing__" else output

    def write_file(self, serial: str, path: str, text: str) -> None:
        """Through base64, so the shell never interprets the content."""
        encoded = base64.b64encode(text.encode()).decode()
        folder = path.rsplit("/", 1)[0]
        self.shell(serial, f"mkdir -p {shlex.quote(folder)} && echo {encoded} | base64 -d > {shlex.quote(path)}")

    def write_content(self, serial: str, user_id: int, uri: str, local: str, timeout: float = 120,
                      stop_when: Callable[[], bool] | None = None, check_every_s: float = 2.0) -> bool:
        """Streams a local file into a content URI (`content write`) inside one Android user.

        `stop_when` is asked every `check_every_s` while the file streams. When it answers True the
        transfer is stopped and False is returned: a receiver that already gave up (the companion app
        once the gallery refused the file) stops reading, and the write would otherwise hang until
        the timeout. True means the whole file was handed over."""
        if not self.binary:
            raise AdbUnavailable("ADB is not installed. Install Android platform-tools and reopen the app.")
        command = f"content write --user {int(user_id)} --uri {shlex.quote(uri)}"
        deadline = time.monotonic() + timeout
        with open(local, "rb") as source:
            process = subprocess.Popen([self.binary, *self.transport_args(serial), "shell", command],
                                       stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                while True:
                    try:
                        stdout, stderr = process.communicate(timeout=max(0.05, min(check_every_s, deadline - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise AdbError("ADB timed out writing a file to the phone") from None
                        if stop_when is not None and stop_when():
                            return False
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        if process.returncode != 0 or stderr.strip():
            raise AdbError((stderr or stdout).decode("utf-8", "replace").strip() or "content write failed")
        return True

    def focused_window(self, serial: str) -> str | None:
        # Android can report a null focus on one display before the active display's window.
        return parse_focused_window(self.shell(serial, "dumpsys window | grep mCurrentFocus; true"))

    def start_user(self, serial: str, user_id: int) -> None:
        self.shell(serial, "am", "start-user", "-w", str(int(user_id)), timeout=60)

    def stop_user(self, serial: str, user_id: int) -> None:
        """Stops every app in the user, its VPN included. Android refuses the user on screen."""
        self.shell(serial, "am", "stop-user", "-w", str(int(user_id)), timeout=60)

    def switch_user(self, serial: str, user_id: int) -> None:
        self.shell(serial, "am", "switch-user", str(int(user_id)), timeout=30)

    def push(self, serial: str, local: str, remote: str, timeout: float = 60) -> None:
        self._run(["-s", validate_serial(serial), "push", local, remote], timeout=timeout)

    def pull(self, serial: str, remote: str, local: str, timeout: float = 180) -> None:
        self._run(["-s", validate_serial(serial), "pull", remote, local], timeout=timeout)

    def set_adb_root(self, serial: str, enabled: bool) -> None:
        """Restarts the phone's adbd as root or as the shell user. Every connection to the phone
        drops while it restarts; a Wi-Fi debugging connection may not come back by itself."""
        self._run(["-s", validate_serial(serial), "root" if enabled else "unroot"], timeout=30)
        self._transports = None  # connection ids change when adbd restarts

    def forward(self, serial: str, remote: str) -> int:
        """Forward a free loopback port to `remote` and return the port."""
        port = parse_int(self._run(["-s", validate_serial(serial), "forward", "tcp:0", remote]))
        if not port:
            raise AdbError("ADB did not report a forwarded port")
        return port

    def remove_forward(self, serial: str, port: int) -> None:
        self._run(["-s", validate_serial(serial), "forward", "--remove", f"tcp:{int(port)}"])

    def screen_awake(self, serial: str) -> bool | None:
        return parse_screen_awake(self.shell(serial, "dumpsys", "power"))

    def lock_screen_showing(self, serial: str) -> bool | None:
        return parse_lock_screen_showing(self.shell(serial,
            "dumpsys activity activities | grep -i keyguardshowing; "
            "dumpsys window | grep -iE 'isKeyguardShowing|ShowingLockscreen|DreamingLockscreen|isStatusBarKeyguard'; true"))

    def reboot(self, serial: str) -> None:
        self._run(["-s", validate_serial(serial), "reboot"])

    def wake_screen(self, serial: str) -> None:
        self.shell(serial, "input", "keyevent", "KEYCODE_WAKEUP")

    def dismiss_lock_screen(self, serial: str) -> None:
        """Dismiss a swipe/none lock screen. A secure lock stays up; we never enter PINs."""
        self.shell(serial, "wm", "dismiss-keyguard")
