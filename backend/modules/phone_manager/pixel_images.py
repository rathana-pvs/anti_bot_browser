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


SERIAL_RE = re.compile(r"[0-9A-Z]{8,20}")
FINGERPRINT_RE = re.compile(r"google/([a-z0-9_]+)/([a-z0-9_]+):([0-9.]+)/([A-Z0-9.]+)/[^/]+:user/release-keys")
MAX_FOLDER_IMAGES = 500


def read_firmware(path: Path) -> dict | None:
    """What a Google image says about itself in its AVB footer: the partition, and the build
    fingerprint (model and exact build). `stock` is whether the bytes still hash to the footer's
    digest: true for an untouched factory image, false once Magisk has patched it. This reads, it
    does not verify Google's signature. None when the file has no readable footer."""
    try:
        with Path(path).open("rb") as src:
            size = src.seek(0, 2)
            if size < 64 or size > MAX_IMAGE_BYTES:
                return None
            src.seek(size - 64)
            footer = src.read(64)
            if footer[:4] != b"AVBf":
                return None
            _original_size, offset, vbmeta_size = struct.unpack(">QQQ", footer[12:36])
            if vbmeta_size < 256 or vbmeta_size > 1024 * 1024 or offset + vbmeta_size > size:
                return None
            src.seek(offset)
            vbmeta = src.read(vbmeta_size)
            if vbmeta[:4] != b"AVB0":
                return None
            auth_size, aux_size = struct.unpack(">QQ", vbmeta[12:28])
            descriptors_offset, descriptors_size = struct.unpack(">QQ", vbmeta[96:112])
            start = 256 + auth_size + descriptors_offset
            descriptors = vbmeta[start:start + descriptors_size]
            properties: dict[str, str] = {}
            hashed = None
            at = 0
            while at + 16 <= len(descriptors):
                tag, length = struct.unpack(">QQ", descriptors[at:at + 16])
                body = descriptors[at + 16:at + 16 + length]
                if tag == 0 and len(body) >= 16:  # property
                    key_len, value_len = struct.unpack(">QQ", body[:16])
                    key = body[16:16 + key_len].decode("utf-8", "replace")
                    properties[key] = body[17 + key_len:17 + key_len + value_len].decode("utf-8", "replace")
                elif tag == 2 and len(body) >= 116:  # hash of the image
                    image_size = struct.unpack(">Q", body[:8])[0]
                    algorithm = body[8:40].rstrip(b"\0").decode("ascii", "replace")
                    name_len, salt_len, digest_len = struct.unpack(">III", body[40:52])
                    base = 116
                    name = body[base:base + name_len].decode("ascii", "replace")
                    salt = body[base + name_len:base + name_len + salt_len]
                    digest = body[base + name_len + salt_len:base + name_len + salt_len + digest_len]
                    hashed = (image_size, algorithm, name, salt, digest)
                at += 16 + length
            if hashed is None or hashed[0] > size:
                return None
            image_size, algorithm, partition, salt, digest = hashed
            stock = False
            if algorithm == "sha256":
                check = hashlib.sha256(salt)
                src.seek(0)
                left = image_size
                while left:
                    chunk = src.read(min(left, 1024 * 1024))
                    if not chunk:
                        break
                    check.update(chunk)
                    left -= len(chunk)
                stock = not left and check.digest() == digest
    except (OSError, struct.error):
        return None
    fingerprint = properties.get(f"com.android.build.{partition}.fingerprint", "")
    found = FINGERPRINT_RE.fullmatch(fingerprint)
    if not found:
        return None
    return {"partition": partition, "fingerprint": fingerprint, "product": found.group(1),
            "android_version": found.group(3), "build_id": found.group(4), "stock": stock}


def _partitions(product: str) -> tuple[str, ...]:
    return ("boot", "vendor_boot") if product in ("oriole", "raven") else ("init_boot",)


def import_pair(product: str | None = None, build_id: str | None = None, partition: str | None = None,
                original: str = "", patched: str = "", made_on: str | None = None) -> dict:
    """Copies an original image and its Magisk patch into the library as a pair. The model, build
    and partition are read from the original's own footer; any given here must agree with it. An
    original without a footer is taken only with all three given, and marked as not read.
    `made_on` is the serial of the phone the patch was made on, when known; a pair keeps every
    phone the same patch was made on."""
    original_path, patched_path = Path(original).expanduser(), Path(patched).expanduser()
    stock, patch = read_firmware(original_path), read_firmware(patched_path)
    if stock:
        if not stock["stock"]:
            raise ImageError(f"{original_path.name} is not an untouched factory image: its bytes no longer match "
                             "its own hash. Use the original from Google's factory zip.")
        for given, read, what in ((product, stock["product"], "model"), (build_id, stock["build_id"], "build"),
                                  (partition, stock["partition"], "partition")):
            if given and given != read:
                raise ImageError(f"{original_path.name} is for {what} {read}, not {given}.")
        product, build_id, partition = stock["product"], stock["build_id"], stock["partition"]
    if patch:
        if patch["stock"]:
            raise ImageError(f"{patched_path.name} is an unchanged factory image, not a Magisk patch.")
        if stock and (patch["fingerprint"], patch["partition"]) != (stock["fingerprint"], stock["partition"]):
            raise ImageError(f"{patched_path.name} was made from {patch['product']} {patch['build_id']} "
                             f"{patch['partition']}, not from this original.")
        if not stock and (patch["product"], patch["build_id"], patch["partition"]) != (product, build_id, partition):
            raise ImageError(f"{patched_path.name} is for {patch['product']} {patch['build_id']}, not {product} {build_id}.")
    if not product or product not in MODELS or not build_id or not BUILD_RE.fullmatch(build_id):
        raise ImageError("Choose a supported Pixel and its exact firmware build ID.")
    if partition not in _partitions(product):
        raise ImageError(f"{partition} is not the partition Magisk patches on a {MODELS[product]}.")
    if made_on is not None and not SERIAL_RE.fullmatch(made_on):
        made_on = None
    with _locked():
        records = _records()
        stock_copy = _store_image(original_path, partition)
        patch_copy = _store_image(patched_path, partition)
        if stock_copy["sha256"] == patch_copy["sha256"]:
            raise ImageError("The original and patched images are identical.")
        identity = hashlib.sha256(json.dumps([product, build_id, partition, stock_copy["sha256"],
                                             patch_copy["sha256"]]).encode()).hexdigest()[:24]
        existing = next((r for r in records if r["id"] == identity), None)
        if existing:
            # The same patch made on another phone (Magisk's output can be byte-identical).
            made = existing.get("made_on") or []
            if made_on and made_on not in made:
                existing["made_on"] = [*made, made_on]
                atomic_write_json(IMAGE_DIR / "index.json", {"version": 1, "pairs": records})
                (IMAGE_DIR / "index.json").chmod(0o600)
            return existing
        row = {"id": identity, "product": product, "model": MODELS[product], "build_id": build_id,
               "partition": partition, "original": stock_copy, "patched": patch_copy,
               "fingerprint": (stock or patch or {}).get("fingerprint"), "firmware_read": stock is not None,
               "made_on": [made_on] if made_on else [], "patch_device_verified": False}
        atomic_write_json(IMAGE_DIR / "index.json", {"version": 1, "pairs": [*records, row]})
        (IMAGE_DIR / "index.json").chmod(0o600)
        return row


def _made_on(path: Path, root: Path) -> str | None:
    """The serial a patched image was filed under (…/patched/<serial>/file.img), if any."""
    for folder in path.parents:
        if folder == root:
            break
        if SERIAL_RE.fullmatch(folder.name):
            return folder.name
    return None


def import_folder(folder: Path) -> dict:
    """Finds the images in a folder (and its subfolders), reads what each one is from its footer,
    and imports each Magisk patch with the untouched original of the same model, build and
    partition. Nothing is matched by file or folder names except the serial a patch was filed under.
    A Magisk APK in the folder is saved too, for Root to install on a phone that has no Magisk app.
    Returns {imported, already, skipped: [{file, reason}], originals: count of originals found,
    magisk: the APK kept (with kept_new) or None}."""
    folder = Path(folder).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise ImageError("Choose a folder that exists on this computer.")
    files = sorted(path for path in folder.rglob("*.img") if path.is_file())
    if len(files) > MAX_FOLDER_IMAGES:
        raise ImageError(f"That folder holds more than {MAX_FOLDER_IMAGES} images. Choose a smaller folder.")
    relative = lambda path: str(path.relative_to(folder))
    skipped, originals, patches = [], {}, []
    for path in files:
        info = read_firmware(path)
        if info is None:
            skipped.append({"file": relative(path), "reason": "No Google firmware footer: model and build can't be read."})
        elif info["product"] not in MODELS:
            skipped.append({"file": relative(path), "reason": f"{info['product']} is not a supported Pixel."})
        elif info["stock"]:
            originals.setdefault((info["fingerprint"], info["partition"]), path)
        else:
            patches.append((path, info))
    known = {row["id"]: list(row.get("made_on") or []) for row in _records()}
    imported, already = [], []
    for path, info in patches:
        original = originals.get((info["fingerprint"], info["partition"]))
        if original is None:
            skipped.append({"file": relative(path), "reason": f"No untouched {info['partition']} original for "
                            f"{MODELS[info['product']]} {info['build_id']} in this folder."})
            continue
        try:
            row = import_pair(original=str(original), patched=str(path), made_on=_made_on(path, folder))
        except ImageError as error:
            skipped.append({"file": relative(path), "reason": str(error)})
            continue
        if row["id"] not in known:
            imported.append(row)
        elif row["id"] not in {done["id"] for done in imported + already}:
            already.append(row)
        known[row["id"]] = row.get("made_on") or []
    from backend.modules.phone_manager import magisk_apk
    magisk, magisk_new = None, False
    for path in sorted(p for p in folder.rglob("*.apk") if p.is_file())[:MAX_FOLDER_IMAGES]:
        try:
            magisk = magisk_apk.save(path, "imported")  # the newest one is kept
            magisk_new = magisk_new or magisk["kept_new"]
        except magisk_apk.ApkError as error:
            skipped.append({"file": relative(path), "reason": str(error)})
    return {"imported": imported, "already": already, "skipped": skipped, "originals": len(originals),
            "magisk": magisk and {**magisk_apk.public(magisk), "kept_new": magisk_new}}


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


def read_phone(client: AdbClient, phone: str) -> dict:
    """The phone's model, exact build, slot and bootloader lock, read live over ADB, and whether it
    is official Google stock firmware. Fixed commands and keys; nothing the phone says is executed."""
    live = next((d for d in client.devices() if d["serial"] == phone or phone in d.get("aliases", [])), None)
    if not live or live["state"] != "device":
        raise AdbError("Connect the phone and allow USB debugging to check its firmware.")
    keys = {"manufacturer": "ro.product.manufacturer", "product": "ro.product.device",
            "build_id": "ro.build.id", "android_version": "ro.build.version.release",
            "fingerprint": "ro.build.fingerprint", "slot": "ro.boot.slot_suffix",
            "flash_locked": "ro.boot.flash.locked"}
    output = client.shell(phone, "; ".join(f"echo {key}=$(getprop {prop})" for key, prop in keys.items()))
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    device = {key: values.get(key, "").strip() for key in keys}
    product, build = device["product"], device["build_id"]
    official = (device["manufacturer"].lower() == "google" and product in MODELS
                and BUILD_RE.fullmatch(build) is not None
                and device["fingerprint"].startswith(f"google/{product}/{product}:{device['android_version']}/{build}/")
                and device["fingerprint"].endswith(":user/release-keys"))
    return {"device": device, "official": official, "connection": live.get("connection")}


def builds_match(product: str, installed: str, image: str) -> bool:
    """The owner accepts suffix differences within one build family on supported Pixels.

    This exception is a flashing policy, not proof that two images have identical bytes.
    Original/patched pair provenance must still match exactly at import.
    """
    return (product in MODELS and BUILD_RE.fullmatch(installed) is not None
            and BUILD_RE.fullmatch(image) is not None
            and installed.split(".")[:2] == image.split(".")[:2])


def matching_pairs(device: dict, official: bool) -> list[dict]:
    return [row for row in listing() if official and row["product"] == device["product"]
            and builds_match(device["product"], device["build_id"], row["build_id"]) and row["integrity_ok"]]


def match_device(serial: str, client: AdbClient | None = None) -> dict:
    """Always read the connected phone; never match a display name or a stale scan."""
    client = client or AdbClient()
    phone = android_devices.canonical_serial(serial)
    holder = f"maintenance:pixel-match:{os.urandom(8).hex()}"
    acquired, _ = android_devices.hold_for_maintenance(phone, holder)
    if not acquired:
        raise AdbError("This phone is busy. Wait for maintenance or automation to finish.")
    try:
        read = read_phone(client, phone)
        device, official = read["device"], read["official"]
        pairs = matching_pairs(device, official)
        matches = [row["id"] for row in pairs]
        reason = ("Model and exact build match. A patch is safest on the phone it was made on."
                  if matches else "No intact image pair matches this phone's model and exact stock firmware build.")
        variants = sorted({row["build_id"] for row in pairs if row["build_id"] != device["build_id"]})
        if variants:
            family = '.'.join(device['build_id'].split('.')[:2])
            reason = (f"Accepted build-family match {family}.*: phone {device['build_id']}; "
                      f"images {', '.join(variants)}. These are not exact-build matches.")
        if not official:
            reason = "The phone could not be verified as a supported Pixel running stock Google firmware."
        try:
            signs = client.root_signs(phone)
        except AdbError:
            signs = None
        from backend.modules.phone_manager.flashing import gallery_fixed
        try:
            gallery = gallery_fixed(client, phone)
        except AdbError:
            gallery = None
        try:   # Rooted debugging or a debuggable build (as on some Samsung ROMs): Fix gallery may use ADB root
            adb_root = client.adb_root_possible(phone)
        except AdbError:
            adb_root = False
        return {"serial": phone, "device": device, "matching_ids": matches, "reason": reason,
                "gallery_fixed": gallery,
                "bootloader_unlocked": device["flash_locked"] == "0", "usb": read["connection"] in (None, "usb"),
                # Only an `su` is root: the Magisk app alone is installed before rooting, to make the patch.
                "magisk_root": bool(signs and "su" in signs["reasons"]),
                "adb_root_possible": adb_root,
                **_magisk_app(client, phone),
                "flashing_available": bool(matches) and device["flash_locked"] == "0"}
    finally:
        phone_reservations.release(phone, holder)


def _magisk_app(client: AdbClient, phone: str) -> dict:
    """The Magisk app on the phone (version code, or None) and the APK saved here; the phone's copy
    is saved when it is newer. Never fails the check."""
    from backend.modules.phone_manager import magisk_apk
    try:
        version = magisk_apk.phone_version(client, phone)
    except AdbError:
        version = None
    try:
        kept = magisk_apk.save_from_phone(client, phone, version) if version is not None else magisk_apk.saved()
    except (AdbError, magisk_apk.ApkError, OSError):
        kept = magisk_apk.saved()
    return {"magisk_app": version, "magisk_apk": magisk_apk.public(kept)}


def image_path(image: dict) -> Path:
    return IMAGE_DIR / f"{image['sha256']}.img"


def get_pair(pair_id: str) -> dict | None:
    return next((row for row in listing() if row["id"] == pair_id), None)
