"""The Magisk app kept in the Pixel image library, so Root can install it on a phone that lacks it.

A Magisk-patched boot image gives the phone `su`, but root requests (Shell, for Read and Backup)
are granted in the Magisk app, so Root installs the app first when the phone has none. One APK is
kept, the newest seen. It comes only from this computer or the phones: an APK in a folder given to
Import folder, or the app already installed on a connected phone (saved when the phone is checked
or rooted). Nothing is downloaded.

An APK is taken as Magisk only when it holds Magisk's own scripts and binaries; its version is read
from `assets/util_functions.sh` (MAGISK_VER / MAGISK_VER_CODE).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path

from backend.modules.phone_manager import pixel_images
from backend.services.adb_client import AdbClient, AdbError
from backend.services.profile_service import atomic_write_json

PACKAGE = "com.topjohnwu.magisk"
MAX_APK_BYTES = 64 * 1024 * 1024
REQUIRED = ("AndroidManifest.xml", "classes.dex", "assets/util_functions.sh", "assets/boot_patch.sh",
            "lib/arm64-v8a/libmagiskinit.so")
VERSION_RE = re.compile(r"""^MAGISK_VER=['"]?([0-9A-Za-z.\-]{1,32})['"]?\s*$""", re.M)
CODE_RE = re.compile(r"^MAGISK_VER_CODE=([0-9]{1,9})\s*$", re.M)
PHONE_PATH_RE = re.compile(r"/data/app/[A-Za-z0-9._~=+\-/]{1,300}/base\.apk")


class ApkError(ValueError):
    pass


def _apk_file() -> Path:
    return pixel_images.IMAGE_DIR / "magisk.apk"


def _meta_file() -> Path:
    return pixel_images.IMAGE_DIR / "magisk.json"


def read_apk(path: Path) -> dict | None:
    """Magisk's version as the APK states it, or None when the file is not a Magisk APK."""
    try:
        path = Path(path)
        if path.stat().st_size > MAX_APK_BYTES:
            return None
        with zipfile.ZipFile(path) as apk:
            names = set(apk.namelist())
            if not all(name in names for name in REQUIRED):
                return None
            info = apk.getinfo("assets/util_functions.sh")
            if info.file_size > 1024 * 1024:
                return None
            script = apk.read(info).decode("utf-8", "replace")
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError, ValueError):
        return None
    version, code = VERSION_RE.search(script), CODE_RE.search(script)
    if not version or not code:
        return None
    return {"version": version.group(1), "version_code": int(code.group(1))}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def saved() -> dict | None:
    """The saved APK's record, with `intact`: whether the file still hashes to what was saved."""
    try:
        meta = json.loads(_meta_file().read_text())
        if not isinstance(meta, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(meta.get("sha256", ""))):
            return None
    except (OSError, ValueError):
        return None
    try:
        intact = _apk_file().stat().st_size == meta.get("size") and _sha256(_apk_file()) == meta["sha256"]
    except OSError:
        intact = False
    return {**meta, "intact": intact}


def save(source: Path, origin: str) -> dict:
    """Copies a Magisk APK into the library when it is newer than the saved one (or none is saved,
    or the saved one is damaged). Returns the record kept, with `kept_new` saying whether it changed."""
    source = Path(source)
    with pixel_images._locked():
        temporary = None
        try:
            with source.open("rb") as src, tempfile.NamedTemporaryFile(dir=pixel_images.IMAGE_DIR, delete=False,
                                                                       suffix=".apk") as dst:
                temporary = Path(dst.name)
                size = 0
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > MAX_APK_BYTES:
                        raise ApkError(f"{source.name} is larger than a Magisk APK can be.")
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            info = read_apk(temporary)
            if info is None:
                raise ApkError(f"{source.name} is not a Magisk APK.")
            current = saved()
            if current and current["intact"] and current["version_code"] >= info["version_code"]:
                return {**current, "kept_new": False}
            record = {**info, "sha256": _sha256(temporary), "size": size, "filename": source.name,
                      "origin": origin, "saved_at": time.time()}
            os.replace(temporary, _apk_file())
            temporary = None
            _apk_file().chmod(0o600)
            atomic_write_json(_meta_file(), record)
            _meta_file().chmod(0o600)
            return {**record, "intact": True, "kept_new": True}
        except OSError as exc:
            raise ApkError(f"Could not copy {source.name}: {exc.strerror}") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def phone_version(client: AdbClient, phone: str) -> int | None:
    """The Magisk app's version code for the phone's owner (user 0, where Root installs it and
    Magisk runs), or None when it is not installed there. Asked of user 0 whichever user is on screen."""
    output = client.shell(phone, f"pm list packages --user 0 --show-versioncode {PACKAGE}")
    found = re.search(rf"^package:{re.escape(PACKAGE)} versionCode:([0-9]+)\s*$", output, re.M)
    return int(found.group(1)) if found else None


def save_from_phone(client: AdbClient, phone: str, version: int | None = None) -> dict | None:
    """Saves the Magisk app installed on a phone when it is newer than the saved one. Returns the
    saved record (new or not); None when neither has one."""
    version = phone_version(client, phone) if version is None else version
    current = saved()
    if version is None or (current and current["intact"] and current["version_code"] >= version):
        return current
    listed = re.search(rf"package:({PHONE_PATH_RE.pattern})", client.shell(phone, f"pm path --user 0 {PACKAGE}"))
    if not listed:
        return current
    pixel_images.IMAGE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=pixel_images.IMAGE_DIR) as folder:
        local = Path(folder) / f"magisk-{phone}.apk"
        client.pull(phone, listed.group(1), str(local))
        return save(local, f"phone {phone}")


def ready_for_root(client: AdbClient, phone: str) -> bool:
    """Before rooting: True when the phone needs the Magisk app installed, False when it has it.
    Raises ApkError when it needs it and the library has no intact APK to install."""
    version = phone_version(client, phone)
    if version is not None:
        try:
            save_from_phone(client, phone, version)
        except (AdbError, ApkError, OSError):
            pass  # keeping a copy is a convenience; the phone already has the app
        return False
    current = saved()
    if not current or not current["intact"]:
        raise ApkError("This phone has no Magisk app, and none is saved in this app to install. Put the Magisk "
                       "APK in a folder and use Import folder, or press Check model and build on a phone that "
                       "has Magisk installed. Nothing was written.")
    return True


def install(client: AdbClient, phone: str) -> dict:
    """Installs the saved Magisk APK for the phone's owner (user 0) and confirms it is there."""
    current = saved()
    if not current or not current["intact"]:
        raise ApkError("The saved Magisk APK is missing or changed. Import it again. Nothing was written.")
    client.install_apk(phone, 0, str(_apk_file()))
    if phone_version(client, phone) is None:
        raise ApkError("The Magisk app did not install. Nothing was written.")
    return current


def public(record: dict | None) -> dict | None:
    return record and {key: record.get(key) for key in ("version", "version_code", "filename", "origin",
                                                         "saved_at", "size", "sha256", "intact")}

