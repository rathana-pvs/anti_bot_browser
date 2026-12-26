"""Root and unroot a Pixel by flashing a saved image pair: the Magisk patch to root, the untouched
original to unroot.

Only the partition the pair is for (init_boot on a Pixel 7 and later, boot on a Pixel 6) and only
the slot the phone is running are written. Before anything is written:
- the pair's files must still hash to what was saved;
- the phone, read live over ADB, must be official Google firmware of the pair's model and an
  accepted build (same first two components, such as CP3A.261005.*), with an unlocked bootloader,
  on a USB cable (fastboot has no Wi-Fi);
- the phone's maintenance reservation is held, so no job, switch or backup can use it meanwhile;
- in the bootloader, fastboot must report the same model, an unlocked bootloader and the same slot.

Rooting installs the Magisk app first when the phone has none (from the APK saved in the library,
see `magisk_apk`), while the phone is still in Android, before anything is written.

A phone that does not come back after a flash can be unrooted from the bootloader: the original of
the pair last flashed on that phone (remembered in `flashes.json`) is written back, after fastboot
confirms the model and slot. Nothing else is ever flashed from the bootloader.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable

from backend.core.resources import phone_reservations
from backend.modules.phone_manager import magisk_apk, pixel_images
from backend.modules.phone_manager.pixel_images import ImageError
from backend.services import android_devices
from backend.services.adb_client import AdbClient, AdbError, SuClient, adb_path, validate_serial
from backend.services.profile_service import atomic_write_json

ROOT, UNROOT = "root", "unroot"
GALLERY = "gallery"
# The gallery fix: on a phone with many Android users, MediaProvider runs out of room for its per-user
# "next row id" markers (an xattr on shared storage), and every new gallery file and screenshot fails for the
# users past that point (December 2026: 28-30 users per phone, 33 reels in one batch). Turning the markers
# off is one persistent property, which only root may set; it stays after unrooting.
GALLERY_PROP = "persist.sys.fuse.backup.nextrowid_enabled"
SU_WAIT_S = 120.0   # Magisk's su appears in /debug_ramdisk once its daemon is up after the restart
BOOTLOADER_WAIT_S = 90.0
BOOT_WAIT_S = 240.0
FLASH_TIMEOUT_S = 180.0
POLL_S = 2.0
DETECTION_TIMEOUT_S = 3.0
logger = logging.getLogger(__name__)

_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()
KEEP_JOBS = 20


class FlashError(RuntimeError):
    pass


def fastboot_path() -> str | None:
    configured = os.environ.get("FASTBOOT_PATH")
    if configured:
        return configured if os.path.isfile(configured) else None
    adb = adb_path()
    sibling = os.path.join(os.path.dirname(adb), "fastboot") if adb else None
    if sibling and os.path.isfile(sibling) and os.access(sibling, os.X_OK):
        return sibling
    return shutil.which("fastboot")


def _fastboot_environment() -> dict[str, str]:
    """System platform-tools must not load the frozen backend's bundled libraries."""
    env = os.environ.copy()
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


class Fastboot:
    def __init__(self, binary: str | None = None):
        self.binary = binary or fastboot_path()

    def _run(self, args: list[str], timeout: float = 30) -> str:
        if not self.binary:
            raise FlashError("fastboot is not installed. Install Android platform-tools and reopen the app.")
        try:
            result = subprocess.run([self.binary, *args], capture_output=True, text=True, timeout=timeout,
                                    check=False, env=_fastboot_environment())
        except subprocess.TimeoutExpired as exc:
            raise FlashError(f"fastboot timed out: {' '.join(args[:3])}") from exc
        except OSError as exc:
            raise FlashError(f"fastboot could not be started: {exc}") from exc
        output = f"{result.stdout}\n{result.stderr}"
        if result.returncode != 0:
            raise FlashError(f"fastboot failed: {output.strip()[-400:]}")
        return output

    def devices(self) -> list[str]:
        output = self._run(["devices"], timeout=DETECTION_TIMEOUT_S)
        if "no permissions" in output.lower() or "permission denied" in output.lower():
            raise FlashError("fastboot cannot access the USB device. Check Android USB/udev permissions. "
                             + output.strip()[-400:])
        devices = []
        for line in output.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "fastboot":
                try:
                    serial = validate_serial(parts[0])
                except ValueError:
                    continue
                devices.append(serial)
        return devices

    def getvar(self, serial: str, name: str) -> str:
        found = re.search(rf"^\s*(?:\(bootloader\)\s*)?{re.escape(name)}:\s*(\S*)",
                          self._run(["-s", validate_serial(serial), "getvar", name],
                                    timeout=DETECTION_TIMEOUT_S), re.M)
        return found.group(1).strip() if found else ""

    def flash(self, serial: str, partition: str, path: str) -> None:
        self._run(["-s", validate_serial(serial), "flash", partition, path], timeout=FLASH_TIMEOUT_S)

    def reboot(self, serial: str) -> None:
        self._run(["-s", validate_serial(serial), "reboot"])


# --- what was flashed on which phone --------------------------------------------------------------

def _flash_log() -> dict[str, dict]:
    path = pixel_images.IMAGE_DIR / "flashes.json"
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(phone: str, record: dict) -> None:
    log = _flash_log()
    log[phone] = record
    pixel_images.IMAGE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_json(pixel_images.IMAGE_DIR / "flashes.json", log)


def last_flash(phone: str) -> dict | None:
    return _flash_log().get(phone)


# --- jobs ------------------------------------------------------------------------------------------

def _public(job: dict) -> dict:
    return {key: job[key] for key in ("id", "phone", "action", "pair_id", "state", "step", "steps", "error",
                                      "warning", "started", "finished", "rooted")}


def get_job(job_id: str) -> dict | None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        return _public(job) if job else None


def running_job(phone: str) -> dict | None:
    with _jobs_lock:
        job = next((job for job in _jobs.values() if job["phone"] == phone and job["state"] == "running"), None)
        return _public(job) if job else None


def _new_job(phone: str, action: str, pair_id: str) -> dict:
    job = {"id": uuid.uuid4().hex, "phone": phone, "action": action, "pair_id": pair_id, "state": "running",
           "step": "Starting", "steps": [], "error": None, "warning": None, "started": time.time(),
           "finished": None, "rooted": None}
    with _jobs_lock:
        _jobs[job["id"]] = job
        for old in sorted(_jobs, key=lambda key: _jobs[key]["started"])[:-KEEP_JOBS]:
            if _jobs[old]["state"] != "running":
                _jobs.pop(old)
    return job


def _step(job: dict, text: str) -> None:
    with _jobs_lock:
        job["step"] = text
        job["steps"].append({"at": time.time(), "text": text})


def _finish(job: dict, state: str, *, error: str | None = None) -> None:
    with _jobs_lock:
        job.update(state=state, error=error, finished=time.time(),
                   step={"done": "Done", "failed": "Stopped"}.get(state, job["step"]))


# --- the process -------------------------------------------------------------------------------

def _image_for(pair: dict, action: str) -> dict:
    return pair["patched"] if action == ROOT else pair["original"]


def _wait(check: Callable[[], bool], seconds: float, sleep: Callable[[float], None]) -> bool:
    """Asks every POLL_S seconds, for about `seconds`; counted in tries so a test's sleep is instant."""
    for _ in range(max(1, int(seconds / POLL_S))):
        try:
            if check():
                return True
        except (AdbError, FlashError):
            pass
        sleep(POLL_S)
    return False


def _wait_for_bootloader(job: dict, fastboot: Fastboot, phone: str,
                         sleep: Callable[[float], None]) -> None:
    """Enumeration can miss a reconnect; also ask this exact serial a read-only question."""
    deadline = time.monotonic() + BOOTLOADER_WAIT_S
    last_error = None
    for _ in range(max(1, int(BOOTLOADER_WAIT_S / POLL_S))):
        if time.monotonic() >= deadline:
            break
        try:
            if phone in fastboot.devices():
                return
        except FlashError as exc:
            last_error = str(exc)
        try:
            if fastboot.getvar(phone, "product"):
                return  # Model, unlocked state and slot are still checked before writing.
        except FlashError as exc:
            # Keep a useful enumeration error (e.g. permissions) over a generic probe timeout.
            if not last_error:
                last_error = str(exc)
        sleep(POLL_S)
    detail = f" Last fastboot error: {last_error}" if last_error else ""
    message = (f"fastboot could not communicate with phone {phone}. Check the USB connection and Android "
               "USB permissions. If the phone is on the bootloader screen, choose Start to return to Android. "
               f"Nothing was written.{detail}")
    _step(job, message)
    logger.warning("Pixel bootloader detection failed for %s: %s", phone, message)
    raise FlashError(message)


def _check_bootloader(fastboot: Fastboot, phone: str, pair: dict, slot: str | None) -> str:
    """Asks the bootloader itself; returns the slot letter to write."""
    product = fastboot.getvar(phone, "product")
    if product != pair["product"]:
        raise FlashError(f"The bootloader says this is {product or 'an unknown phone'}, not {pair['product']}. Nothing was written.")
    if fastboot.getvar(phone, "unlocked") != "yes":
        raise FlashError("The bootloader is locked. Nothing was written.")
    current = fastboot.getvar(phone, "current-slot").lstrip("_")
    if current not in ("a", "b") or (slot and current != slot):
        raise FlashError(f"The bootloader's active slot ({current or 'unknown'}) is not the one Android ran from ({slot}). "
                         "Usually a system update was waiting and this restart installed it, so the phone may now run "
                         "another build. Nothing was written. Let it start, then press Check model and build again.")
    return current


def _write(fastboot: Fastboot, job: dict, phone: str, pair: dict, action: str, slot: str) -> None:
    image = _image_for(pair, action)
    if not pixel_images._integrity(image, pair["partition"]):
        raise FlashError("The saved image changed since it was imported. Nothing was written.")
    partition = f"{pair['partition']}_{slot}"
    _step(job, f"Writing the {'Magisk patch' if action == ROOT else 'original'} to {partition}")
    _remember(phone, {"pair_id": pair["id"], "action": action, "slot": slot, "partition": partition,
                      "state": "writing", "at": time.time()})
    fastboot.flash(phone, partition, str(pixel_images.image_path(image)))
    _remember(phone, {"pair_id": pair["id"], "action": action, "slot": slot, "partition": partition,
                      "state": "written", "at": time.time()})


def _back_in_android(job: dict, client: AdbClient, fastboot: Fastboot, phone: str, action: str,
                     sleep: Callable[[float], None]) -> None:
    _step(job, "Restarting the phone")
    fastboot.reboot(phone)
    _step(job, "Waiting for Android to start")
    booted = _wait(lambda: client.shell(phone, "getprop sys.boot_completed").strip() == "1", BOOT_WAIT_S, sleep)
    if not booted:
        raise FlashError("The phone did not finish starting. If it is stuck, hold Power + Volume down to open the "
                         "bootloader, connect it, and use “Flash the original back”.")
    try:
        signs = client.root_signs(phone)
    except AdbError:
        signs = None
    rooted = bool(signs and "su" in signs["reasons"])  # the Magisk app alone is not root
    with _jobs_lock:
        job["rooted"] = rooted
        if action == ROOT and not rooted:
            job["warning"] = ("Android started, but no su was found yet. Open the Magisk app on the phone once to "
                              "finish setting it up.")
        if action == UNROOT and rooted:
            job["warning"] = "Android started, but su is still there. The Magisk app may need to be removed by hand."


def _flash(job: dict, pair: dict, slot: str, client: AdbClient, fastboot: Fastboot, action: str,
           sleep: Callable[[float], None], from_bootloader: bool = False, install_magisk: bool = False) -> None:
    """One root or unroot: into the bootloader, checked, written, and back in Android. Raises on a problem."""
    phone = job["phone"]
    if install_magisk:
        _step(job, "Installing the Magisk app")
        installed = magisk_apk.install(client, phone)
        _step(job, f"Installed Magisk {installed['version']}")
    if not from_bootloader:
        _step(job, "Restarting into the bootloader")
        client.reboot_bootloader(phone)
        _step(job, "Waiting for the bootloader")
        _wait_for_bootloader(job, fastboot, phone, sleep)
    _step(job, "Checking the bootloader")
    try:
        _check_bootloader(fastboot, phone, pair, slot)
    except FlashError:
        try:
            fastboot.reboot(phone)
        except FlashError:
            pass
        raise
    _write(fastboot, job, phone, pair, action, slot)
    _back_in_android(job, client, fastboot, phone, action, sleep)


def _run(job: dict, pair: dict, slot: str, client: AdbClient, fastboot: Fastboot, holder: str,
         sleep: Callable[[float], None], from_bootloader: bool, install_magisk: bool = False) -> None:
    phone, action = job["phone"], job["action"]
    try:
        _flash(job, pair, slot, client, fastboot, action, sleep, from_bootloader, install_magisk)
        _finish(job, "done")
    except (FlashError, AdbError, ImageError, magisk_apk.ApkError) as exc:
        _finish(job, "failed", error=str(exc))
    except Exception as exc:  # never leave the job "running"
        _finish(job, "failed", error=f"Unexpected error: {exc}")
    finally:
        android_devices._root_cache.pop(phone, None)
        phone_reservations.release(phone, holder)


def _read_for_flash(client: AdbClient, phone: str) -> dict:
    """The phone read live, refused unless it is a stock Pixel on USB."""
    read = pixel_images.read_phone(client, phone)
    if read["connection"] not in (None, "usb"):
        raise FlashError("Connect the phone with a USB cable: the bootloader can't be reached over Wi-Fi.")
    if not read["official"]:
        raise FlashError("The phone could not be verified as a supported Pixel running stock Google firmware.")
    return {**read["device"], "official": read["official"]}


def _check_for_flash(client: AdbClient, phone: str, device: dict, pair: dict, action: str) -> tuple[str, bool]:
    """Everything that can be checked from Android before `pair` is written: its slot, and whether the Magisk
    app must be installed first."""
    if (device["product"] != pair["product"] or not
            pixel_images.builds_match(device["product"], device["build_id"], pair["build_id"])):
        raise FlashError(f"This phone runs {device['product']} {device['build_id']}; the pair is for "
                         f"{pair['product']} {pair['build_id']}. Nothing was written.")
    if device["flash_locked"] != "0":
        raise FlashError("The bootloader is locked. Unlocking it wipes the phone, so it is never done here.")
    slot = device["slot"].lstrip("_")
    if slot not in ("a", "b"):
        raise FlashError("The phone's active slot could not be read.")
    try:
        install_magisk = action == ROOT and magisk_apk.ready_for_root(client, phone)
    except magisk_apk.ApkError as exc:
        raise FlashError(str(exc)) from exc
    return slot, install_magisk


def start(serial: str, pair_id: str, action: str, *, client: AdbClient | None = None,
          fastboot: Fastboot | None = None, sleep: Callable[[float], None] = time.sleep,
          background: bool = True) -> dict:
    """Checks everything that can be checked from Android, holds the phone, and starts flashing."""
    if action not in (ROOT, UNROOT):
        raise FlashError("Choose root or unroot.")
    client = client or AdbClient()
    fastboot = fastboot or Fastboot()
    if not fastboot.binary:
        raise FlashError("fastboot is not installed. Install Android platform-tools and reopen the app.")
    phone = android_devices.canonical_serial(serial)
    pair = pixel_images.get_pair(pair_id)
    if pair is None:
        raise FlashError("That image pair is not in the library.")
    if not pair["integrity_ok"]:
        raise FlashError("That image pair's files are missing or changed. Import it again.")
    if running_job(phone):
        raise FlashError("This phone is already being flashed.")
    holder = f"maintenance:pixel-{action}:{uuid.uuid4().hex[:12]}"
    acquired, current = android_devices.hold_for_maintenance(phone, holder)
    if not acquired:
        raise FlashError(f"This phone is busy ({current.get('holder', 'in use')}). Wait for it to finish.")
    try:
        device = _read_for_flash(client, phone)
        slot, install_magisk = _check_for_flash(client, phone, device, pair, action)
    except Exception:
        phone_reservations.release(phone, holder)
        raise
    job = _new_job(phone, action, pair_id)
    if device["build_id"] != pair["build_id"]:
        _step(job, f"Accepted build-family match: phone {device['build_id']}, image {pair['build_id']}")
    args = (job, pair, slot, client, fastboot, holder, sleep, False, install_magisk)
    if background:
        threading.Thread(target=_run, args=args, daemon=True, name=f"pixel-{action}-{phone}").start()
    else:
        _run(*args)
    return get_job(job["id"])


def bootloader_phones(fastboot: Fastboot | None = None) -> list[dict]:
    """Phones in the bootloader now, each with the pair last flashed on it (the only one that can be
    written back from here)."""
    fastboot = fastboot or Fastboot()
    if not fastboot.binary:
        return []
    try:
        serials = fastboot.devices()
    except FlashError:
        return []
    result = []
    for serial in serials:
        record = last_flash(serial)
        pair = pixel_images.get_pair(record["pair_id"]) if record else None
        result.append({"serial": serial, "last_flash": record,
                       "pair": pair and {key: pair[key] for key in ("id", "model", "build_id", "partition")},
                       "can_restore": bool(pair and pair["integrity_ok"])})
    return result


def restore_from_bootloader(serial: str, *, client: AdbClient | None = None, fastboot: Fastboot | None = None,
                            sleep: Callable[[float], None] = time.sleep, background: bool = True) -> dict:
    """Writes back the original of the pair last flashed on a phone that is in the bootloader."""
    client = client or AdbClient()
    fastboot = fastboot or Fastboot()
    phone = validate_serial(serial)
    if phone not in fastboot.devices():
        raise FlashError("That phone is not in the bootloader.")
    record = last_flash(phone)
    pair = pixel_images.get_pair(record["pair_id"]) if record else None
    if pair is None or not pair["integrity_ok"]:
        raise FlashError("This app has not flashed this phone, so it does not know which original to write back.")
    if running_job(phone):
        raise FlashError("This phone is already being flashed.")
    holder = f"maintenance:pixel-unroot:{uuid.uuid4().hex[:12]}"
    acquired, current = android_devices.hold_for_maintenance(phone, holder)
    if not acquired:
        raise FlashError(f"This phone is busy ({current.get('holder', 'in use')}). Wait for it to finish.")
    job = _new_job(phone, UNROOT, pair["id"])
    args = (job, pair, record.get("slot"), client, fastboot, holder, sleep, True)
    if background:
        threading.Thread(target=_run, args=args, daemon=True, name=f"pixel-restore-{phone}").start()
    else:
        _run(*args)
    return get_job(job["id"])


# --- the gallery fix -------------------------------------------------------------------------------

def gallery_fixed(client: AdbClient, phone: str) -> bool:
    """The gallery markers are turned off (the fix is in place). Read-only."""
    return client.shell(phone, f"getprop {GALLERY_PROP}").strip() == "false"


def _wait_for_su(client: AdbClient, phone: str, sleep: Callable[[float], None]) -> str | None:
    found = {"su": None}

    def ready() -> bool:
        found["su"] = client.su_path(phone)
        return bool(found["su"])

    _wait(ready, SU_WAIT_S, sleep)
    return found["su"]


def _set_with_su(job: dict, client: AdbClient, phone: str, su: str) -> None:
    _step(job, f"Turning the gallery markers off ({GALLERY_PROP}=false) through su")
    SuClient(client, su).shell(phone, "setprop", GALLERY_PROP, "false", timeout=60)


def _set_with_adb_root(job: dict, client: AdbClient, phone: str, sleep: Callable[[float], None]) -> None:
    """ADB as root for one setprop, then back to the shell user, the phone held all along."""
    _step(job, "Restarting ADB as root")
    client.set_adb_root(phone, True)
    try:
        if not _wait(lambda: client.shell(phone, "id -u").strip() == "0", 30, sleep):
            raise FlashError("ADB did not come back as root. Nothing was changed.")
        _step(job, f"Turning the gallery markers off ({GALLERY_PROP}=false)")
        client.shell(phone, "setprop", GALLERY_PROP, "false")
    finally:
        _step(job, "Restarting ADB as the shell user")
        client.set_adb_root(phone, False)
        android_devices._root_cache.pop(phone, None)
        if not _wait(lambda: client.shell(phone, "id -u").strip() not in ("", "0"), 30, sleep):
            raise FlashError("ADB still runs as root. Turn Rooted debugging off on the phone before it is used again.")


def _run_gallery(job: dict, mode: str, client: AdbClient, fastboot: Fastboot, holder: str,
                 sleep: Callable[[float], None], pair: dict | None = None, slot: str = "",
                 install_magisk: bool = False) -> None:
    phone = job["phone"]
    try:
        if mode == "su":
            _set_with_su(job, client, phone, client.su_path(phone) or "")
        elif mode == "adb_root":
            _set_with_adb_root(job, client, phone, sleep)
        else:  # root by flashing, set, and always flash the original back
            _step(job, "Rooting for the change: the Magisk patch is written, then the original again")
            _flash(job, pair, slot, client, fastboot, ROOT, sleep, install_magisk=install_magisk)
            changed = False
            try:
                su = _wait_for_su(client, phone, sleep)
                if not su:
                    raise FlashError("The phone started rooted, but no su appeared. Nothing was changed.")
                _set_with_su(job, client, phone, su)
                changed = gallery_fixed(client, phone)
            finally:
                _step(job, "Unrooting: writing the original back")
                _flash(job, pair, slot, client, fastboot, UNROOT, sleep)
            if not changed:
                raise FlashError("The setting did not take. The phone was unrooted again.")
        if not gallery_fixed(client, phone):
            raise FlashError("The setting was not kept after the phone restarted.")
        with _jobs_lock:
            job["warning"] = None   # a root step's "open Magisk" hint does not apply: su was used and is gone
        _step(job, "Gallery fixed: new files and screenshots work for every Android user")
        _finish(job, "done")
    except (FlashError, AdbError, ImageError, magisk_apk.ApkError) as exc:
        _finish(job, "failed", error=str(exc))
    except Exception as exc:  # never leave the job "running"
        _finish(job, "failed", error=f"Unexpected error: {exc}")
    finally:
        android_devices._root_cache.pop(phone, None)
        phone_reservations.release(phone, holder)


def start_gallery_fix(serial: str, *, client: AdbClient | None = None, fastboot: Fastboot | None = None,
                      sleep: Callable[[float], None] = time.sleep, background: bool = True) -> dict:
    """Turns the gallery markers off, holding the phone throughout so no job, switch or backup runs on it.
    Uses su when the phone has one, else ADB root where the build allows it, else Phone Manager's Magisk patch
    for the phone's build, flashed only for the change and always flashed back to the original."""
    client = client or AdbClient()
    fastboot = fastboot or Fastboot()
    phone = android_devices.canonical_serial(serial)
    if running_job(phone):
        raise FlashError("This phone is already being worked on.")
    holder = f"maintenance:gallery-fix:{uuid.uuid4().hex[:12]}"
    acquired, current = android_devices.hold_for_maintenance(phone, holder)
    if not acquired:
        raise FlashError(f"This phone is busy ({current.get('holder', 'in use')}). Wait for it to finish.")
    pair, slot, install_magisk = None, "", False
    try:
        if gallery_fixed(client, phone):
            phone_reservations.release(phone, holder)
            job = _new_job(phone, GALLERY, "")
            _step(job, "Already fixed: the gallery markers are off")
            _finish(job, "done")
            return get_job(job["id"])
        if client.su_path(phone):
            mode = "su"
        elif client.adb_root_possible(phone):
            mode = "adb_root"
        else:
            mode = "flash"
            if not fastboot.binary:
                raise FlashError("This phone has no root. Rooting it needs fastboot: install Android platform-tools.")
            device = _read_for_flash(client, phone)
            pair = next(iter(pixel_images.matching_pairs(device, device["official"])), None)
            if pair is None:
                raise FlashError(f"This phone has no root, and no saved image pair matches {device['product']} "
                                 f"{device['build_id']}. Import its original and Magisk-patched images first.")
            slot, install_magisk = _check_for_flash(client, phone, device, pair, ROOT)
    except Exception:
        phone_reservations.release(phone, holder)
        raise
    job = _new_job(phone, GALLERY, pair["id"] if pair else "")
    _step(job, {"su": "Root found (su): changing the setting directly",
                "adb_root": "This build allows ADB root: changing the setting through it",
                "flash": f"No root: using the saved pair for {pair['model'] if pair else ''} {pair['build_id'] if pair else ''}"}[mode])
    args = (job, mode, client, fastboot, holder, sleep, pair, slot, install_magisk)
    if background:
        threading.Thread(target=_run_gallery, args=args, daemon=True, name=f"gallery-fix-{phone}").start()
    else:
        _run_gallery(*args)
    return get_job(job["id"])
