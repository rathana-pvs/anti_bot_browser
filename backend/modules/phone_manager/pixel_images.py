"""Local Pixel image pairs and read-only matching against a live phone.

An imported label is not proof that a patched image belongs to a phone. Matching
here establishes model/build compatibility only; this module never flashes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
from contextlib import contextmanager
from pathlib import Path

from backend.config import DATA_DIR
from backend.core.resources import phone_reservations
from backend.services import android_devices
from backend.services.adb_client import AdbClient, AdbError
from backend.services.profile_service import atomic_write_json

IMAGE_DIR = DATA_DIR / "phone_manager" / "pixel_images"
MODELS = {"oriole": "Pixel 6", "raven": "Pixel 6 Pro", "panther": "Pixel 7",
          "cheetah": "Pixel 7 Pro", "husky": "Pixel 8 Pro"}
BUILD_RE = re.compile(r"^[A-Z0-9]+\.[0-9]{6}\.[A-Z0-9]+(?:\.[A-Z0-9]+)*$")
MAX_IMAGE_BYTES = 128 * 1024 * 1024


class ImageError(ValueError):
    pass


@contextmanager
def _locked():
    import fcntl
    IMAGE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    IMAGE_DIR.chmod(0o700)
    with (IMAGE_DIR / "library.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _records() -> list[dict]:
    path = IMAGE_DIR / "index.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
        if data["version"] != 1 or not isinstance(data["pairs"], list):
            raise ValueError("Invalid index")
        return data["pairs"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ImageError("The Pixel image library index could not be read. Keep it for recovery.") from exc


def _header(head: bytes, size: int, partition: str) -> None:
    if size > MAX_IMAGE_BYTES or len(head) < 64:
        raise ImageError("Choose a boot image no larger than 128 MiB.")
    if partition == "vendor_boot":
        valid = head[:8] == b"VNDRBOOT" and struct.unpack_from("<I", head, 8)[0] in (3, 4)
    else:
        valid = head[:8] == b"ANDROID!" and struct.unpack_from("<I", head, 40)[0] in (3, 4)
        if valid:
            kernel, ramdisk = struct.unpack_from("<II", head, 8)
            valid = kernel + ramdisk <= size and (kernel == 0 if partition == "init_boot" else kernel > 0)
    if not valid:
        raise ImageError(f"The file is not a supported {partition} image.")


def _store_image(source: Path, partition: str) -> dict:
    """Hash the bytes actually copied, then publish one immutable content-addressed file."""
    temporary = None
    try:
        with source.open("rb") as src, tempfile.NamedTemporaryFile(dir=IMAGE_DIR, delete=False) as dst:
            temporary = Path(dst.name)
            head = src.read(64)
            digest = hashlib.sha256()
            size = 0
            chunk = head
            while chunk:
                size += len(chunk)
                if size > MAX_IMAGE_BYTES:
                    raise ImageError("Choose a boot image no larger than 128 MiB.")
                digest.update(chunk)
                dst.write(chunk)
                chunk = src.read(1024 * 1024)
            _header(head, size, partition)
            dst.flush()
            os.fsync(dst.fileno())
        sha = digest.hexdigest()
        os.replace(temporary, IMAGE_DIR / f"{sha}.img")
        return {"sha256": sha, "size": size, "filename": source.name}
    except OSError as exc:
        raise ImageError(f"Could not copy image {source.name}: {exc.strerror}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def import_pair(product: str, build_id: str, partition: str, original: str, patched: str) -> dict:
    if product not in MODELS or not BUILD_RE.fullmatch(build_id):
        raise ImageError("Choose a supported Pixel and its exact firmware build ID.")
    allowed = ("boot", "vendor_boot") if product in ("oriole", "raven") else ("init_boot",)
    if partition not in allowed:
        raise ImageError("This partition is not supported for the selected Pixel.")
    with _locked():
        records = _records()
        stock = _store_image(Path(original).expanduser(), partition)
        patch = _store_image(Path(patched).expanduser(), partition)
        if stock["sha256"] == patch["sha256"]:
            raise ImageError("The original and patched images are identical.")
        identity = hashlib.sha256(json.dumps([product, build_id, partition, stock["sha256"],
                                             patch["sha256"]]).encode()).hexdigest()[:24]
        existing = next((r for r in records if r["id"] == identity), None)
        if existing:
            return existing
        row = {"id": identity, "product": product, "model": MODELS[product], "build_id": build_id,
               "partition": partition, "original": stock, "patched": patch,
               "patch_device_verified": False}
        atomic_write_json(IMAGE_DIR / "index.json", {"version": 1, "pairs": [*records, row]})
        (IMAGE_DIR / "index.json").chmod(0o600)
        return row


def _integrity(image: dict, partition: str) -> bool:
    sha = image.get("sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        return False
    try:
        path = IMAGE_DIR / f"{sha}.img"
        if path.stat().st_size != image["size"]:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as src:
            head = src.read(64)
            _header(head, image["size"], partition)
            digest.update(head)
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == sha
    except (OSError, ValueError, KeyError):
        return False


def listing() -> list[dict]:
    rows = _records()
    return [{**row, "integrity_ok": all(_integrity(row[key], row["partition"]) for key in ("original", "patched"))}
            for row in sorted(rows, key=lambda r: (r["model"], r["build_id"], r["id"]))]


def match_device(serial: str, client: AdbClient | None = None) -> dict:
    """Always read the connected phone; never match a display name or a stale scan."""
    client = client or AdbClient()
    phone = android_devices.canonical_serial(serial)
    holder = f"maintenance:pixel-match:{os.urandom(8).hex()}"
    acquired, _ = android_devices.hold_for_maintenance(phone, holder)
    if not acquired:
        raise AdbError("This phone is busy. Wait for maintenance or automation to finish.")
    try:
        live = next((d for d in client.devices() if d["serial"] == phone or phone in d.get("aliases", [])), None)
        if not live or live["state"] != "device":
            raise AdbError("Connect the phone and allow USB debugging to check its firmware.")
        keys = {"manufacturer": "ro.product.manufacturer", "product": "ro.product.device",
                "build_id": "ro.build.id", "android_version": "ro.build.version.release",
                "fingerprint": "ro.build.fingerprint", "slot": "ro.boot.slot_suffix",
                "flash_locked": "ro.boot.flash.locked"}
        # Fixed commands and keys; no phone-provided strings are executed.
        output = client.shell(phone, "; ".join(f"echo {key}=$(getprop {prop})" for key, prop in keys.items()))
        values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        device = {key: values.get(key, "").strip() for key in keys}
        product, build = device["product"], device["build_id"]
        official = (device["manufacturer"].lower() == "google" and product in MODELS
                    and BUILD_RE.fullmatch(build) is not None
                    and device["fingerprint"].startswith(f"google/{product}/{product}:{device['android_version']}/{build}/")
                    and device["fingerprint"].endswith(":user/release-keys"))
        pairs = listing()
        matches = [row["id"] for row in pairs if official and row["product"] == product
                   and row["build_id"] == build and row["integrity_ok"]]
        reason = ("Model and exact build match. The patched image's device of origin is still unverified."
                  if matches else "No intact image pair matches this phone's model and exact stock firmware build.")
        if not official:
            reason = "The phone could not be verified as a supported Pixel running stock Google firmware."
        return {"serial": phone, "device": device, "matching_ids": matches, "reason": reason,
                "bootloader_unlocked": device["flash_locked"] == "0", "flashing_available": False}
    finally:
        phone_reservations.release(phone, holder)
