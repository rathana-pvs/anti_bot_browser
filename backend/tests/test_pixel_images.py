"""Pixel images must match live stock firmware exactly and retain their bytes privately."""
import struct

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import module_registry
from backend.core.resources import phone_reservations
from backend.modules.phone_manager import module as phone_manager_module  # noqa: F401
from backend.modules.phone_manager import pixel_images
from backend.services.adb_client import AdbError
from backend.services.web_gateway import GATEWAY_HEADER

BUILD = "CP4A.261205.008.B2"
SERIAL = "PIXEL123"


@pytest.fixture
def images(tmp_path, monkeypatch):
    monkeypatch.setattr(pixel_images, "IMAGE_DIR", tmp_path / "library")
    monkeypatch.setattr(pixel_images.android_devices, "canonical_serial", lambda serial: serial)
    monkeypatch.setattr(pixel_images.android_devices, "hold_for_maintenance",
                        lambda phone, holder: phone_reservations.acquire(phone, holder, recovery="review"))
    return tmp_path


def image(path, patch=False, partition="init_boot"):
    data = bytearray(8192)
    if partition == "vendor_boot":
        data[:8] = b"VNDRBOOT"
        struct.pack_into("<I", data, 8, 4)
    else:
        data[:8] = b"ANDROID!"
        struct.pack_into("<II", data, 8, 0 if partition == "init_boot" else 64, 64)
        struct.pack_into("<I", data, 40, 4)
    data[-1] = int(patch)
    path.write_bytes(data)
    return str(path)


def pair(root, product="cheetah", build=BUILD, partition="init_boot"):
    return pixel_images.import_pair(product, build, partition,
                                   image(root / "original.img", partition=partition),
                                   image(root / "patched.img", True, partition))


class Phone:
    def __init__(self, product="cheetah", build=BUILD, fingerprint=None):
        self.commands = []
        self.output = "\n".join(["manufacturer=Google", f"product={product}", f"build_id={build}",
                                 "android_version=17", "slot=_a", "flash_locked=0",
                                 "fingerprint=" + (fingerprint or f"google/{product}/{product}:17/{build}/123:user/release-keys")])

    def devices(self):
        return [{"serial": SERIAL, "state": "device", "connection": "usb"}]

    def shell(self, serial, command):
        self.commands.append(command)
        return self.output


def test_import_copies_and_deduplicates_without_depending_on_source(images):
    first = pair(images)
    assert pair(images)["id"] == first["id"]
    (images / "original.img").unlink()
    (images / "patched.img").unlink()
    rows = pixel_images.listing()
    assert len(rows) == 1 and rows[0]["integrity_ok"]
    assert not rows[0]["patch_device_verified"]
    assert (pixel_images.IMAGE_DIR.stat().st_mode & 0o777) == 0o700
    assert (pixel_images.IMAGE_DIR / "index.json").stat().st_mode & 0o777 == 0o600


def test_match_reads_live_firmware_and_does_not_flash(images):
    saved = pair(images)
    phone = Phone()
    result = pixel_images.match_device(SERIAL, phone)
    assert result["matching_ids"] == [saved["id"]]
    assert not result["flashing_available"]
    assert result["bootloader_unlocked"]
    assert len(phone.commands) == 1 and "getprop ro.build.id" in phone.commands[0]
    assert phone_reservations.holder(SERIAL) is None


@pytest.mark.parametrize("phone", [Phone(product="husky"), Phone(build="CP4A.261105.040.A1"),
                                  Phone(fingerprint="custom/cheetah/cheetah:17/build/123:userdebug/test-keys")])
def test_other_model_build_or_custom_firmware_never_match(images, phone):
    pair(images)
    assert pixel_images.match_device(SERIAL, phone)["matching_ids"] == []


def test_tampered_file_is_not_a_match(images):
    saved = pair(images)
    path = pixel_images.IMAGE_DIR / (saved["patched"]["sha256"] + ".img")
    content = bytearray(path.read_bytes())
    content[-1] ^= 1
    path.write_bytes(content)
    assert pixel_images.listing()[0]["integrity_ok"] is False
    assert pixel_images.match_device(SERIAL, Phone())["matching_ids"] == []


def test_busy_phone_is_not_read_and_another_holder_is_preserved(images):
    phone_reservations.acquire(SERIAL, "post:busy")
    phone = Phone()
    with pytest.raises(AdbError, match="busy"):
        pixel_images.match_device(SERIAL, phone)
    assert not phone.commands
    assert phone_reservations.holder(SERIAL)["holder"] == "post:busy"


def test_disconnected_phone_releases_its_matching_reservation(images):
    phone = Phone()
    phone.devices = lambda: []
    with pytest.raises(AdbError, match="Connect"):
        pixel_images.match_device(SERIAL, phone)
    assert phone_reservations.holder(SERIAL) is None


@pytest.mark.parametrize("product,partition", [("panther", "vendor_boot"), ("husky", "boot"), ("unknown", "boot")])
def test_incompatible_partition_or_unsupported_model_is_rejected(images, product, partition):
    with pytest.raises(pixel_images.ImageError):
        pair(images, product=product, partition=partition)
    assert pixel_images.listing() == []


def test_wrong_header_and_identical_pair_are_rejected(images):
    stock = image(images / "original.img", partition="vendor_boot")
    with pytest.raises(pixel_images.ImageError, match="not a supported"):
        pixel_images.import_pair("cheetah", BUILD, "init_boot", stock, stock)
    stock = image(images / "original.img")
    with pytest.raises(pixel_images.ImageError, match="identical"):
        pixel_images.import_pair("cheetah", BUILD, "init_boot", stock, stock)


def test_corrupted_index_is_preserved_on_import(images):
    pixel_images.IMAGE_DIR.mkdir()
    index = pixel_images.IMAGE_DIR / "index.json"
    index.write_text("broken")
    with pytest.raises(pixel_images.ImageError, match="recovery"):
        pair(images)
    assert index.read_text() == "broken"


def test_desktop_routes_and_gateway_isolation(images, monkeypatch):
    pair(images)
    app = FastAPI()
    module_registry.include_modules(app)
    api = TestClient(app)
    monkeypatch.setattr(pixel_images, "AdbClient", Phone)
    assert api.get("/api/phone-manager/pixel-images").json()[0]["integrity_ok"]
    assert api.post(f"/api/phone-manager/phones/{SERIAL}/pixel-images/match").json()["matching_ids"]
    for method, path in [("GET", "/api/phone-manager/pixel-images"),
                         ("POST", f"/api/phone-manager/phones/{SERIAL}/pixel-images/match")]:
        assert api.request(method, path, headers={GATEWAY_HEADER: "1"}).status_code == 403
