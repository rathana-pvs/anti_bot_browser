"""Pixel images must match the model and accepted firmware family and retain their bytes privately."""
import struct
from pathlib import Path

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
        self.commands, self.adb_root = [], False
        self.output = "\n".join(["manufacturer=Google", f"product={product}", f"build_id={build}",
                                 "android_version=17", "slot=_a", "flash_locked=0",
                                 "fingerprint=" + (fingerprint or f"google/{product}/{product}:17/{build}/123:user/release-keys")])

    def devices(self):
        return [{"serial": SERIAL, "state": "device", "connection": "usb"}]

    def shell(self, serial, command):
        self.commands.append(command)
        return self.output

    def root_signs(self, serial):
        return {"rooted": False, "reasons": []}

    def adb_root_possible(self, serial):
        return self.adb_root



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


@pytest.mark.parametrize("product", list(pixel_images.MODELS))
@pytest.mark.parametrize("installed,image,accepted", [
    ("CP3A.261005.002.A2", "CP3A.261005.002.A1", True),
    ("CP3A.261005.005.B2", "CP3A.261005.002.A1", True),
    ("CP4A.261205.008.B2", "CP4A.261205.040.A1", True),
    ("CP4A.261205.003.A1", "CP4A.261205.008.B2", True),
    ("CP4A.261205.008.B2", "CP4A.261205.003.A1", True),
    ("CP4A.261205.008.B2", "CP4A.261105.040.A1", False),
    ("CP4A.261005.002.A1", "CP3A.261005.002.A1", False),
    ("CP3A.2610050.002.A1", "CP3A.261005.002.A1", False),
    ("CP3A.261005", "CP3A.261005.002.A1", False),
])
def test_build_family_matching_for_every_supported_pixel(product, installed, image, accepted):
    assert pixel_images.builds_match(product, installed, image) is accepted


@pytest.mark.parametrize("product,partition", [("raven", "boot"), ("husky", "init_boot")])
def test_match_explains_accepted_suffix_differences(images, product, partition):
    saved = pair(images, product=product, build="CP3A.261005.002.A1", partition=partition)
    result = pixel_images.match_device(SERIAL, Phone(product=product, build="CP3A.261005.005.B2"))
    assert result["matching_ids"] == [saved["id"]]
    assert result["flashing_available"]
    assert "Accepted build-family match CP3A.261005.*" in result["reason"]
    assert "not exact-build matches" in result["reason"]


def test_build_family_never_matches_another_model(images):
    pair(images, product="cheetah", build="CP3A.261005.002.A1")
    result = pixel_images.match_device(SERIAL, Phone(product="husky", build="CP3A.261005.002.A2"))
    assert result["matching_ids"] == []


def test_match_reads_live_firmware_and_does_not_flash(images):
    saved = pair(images)
    phone = Phone()
    result = pixel_images.match_device(SERIAL, phone)
    assert result["matching_ids"] == [saved["id"]]
    # A match only reads: it says flashing is possible (matching pair, unlocked) but writes nothing.
    assert result["flashing_available"]
    assert result["bootloader_unlocked"]
    assert "getprop ro.build.id" in phone.commands[0]
    # Besides the firmware, only whether the gallery fix is in place and the Magisk app is installed are read.
    assert phone.commands[1:] == ["getprop persist.sys.fuse.backup.nextrowid_enabled",
                                  "pm list packages --user 0 --show-versioncode com.topjohnwu.magisk"]
    assert result["gallery_fixed"] is False
    assert result["magisk_app"] is None and result["magisk_apk"] is None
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


def test_routes_answer_on_this_pc_and_through_web_access(images, monkeypatch):
    pair(images)
    app = FastAPI()
    module_registry.include_modules(app)
    api = TestClient(app)
    monkeypatch.setattr(pixel_images, "AdbClient", Phone)
    assert api.get("/api/phone-manager/pixel-images").json()[0]["integrity_ok"]
    assert api.post(f"/api/phone-manager/phones/{SERIAL}/pixel-images/match").json()["matching_ids"]
    for method, path in [("GET", "/api/phone-manager/pixel-images"),
                         ("POST", f"/api/phone-manager/phones/{SERIAL}/pixel-images/match")]:
        assert api.request(method, path, headers={GATEWAY_HEADER: "1"}).status_code == 200


# --- reading the model and build from the image's own AVB footer ----------------------------------

def avb_image(path, product="cheetah", build=BUILD, partition="init_boot", patched=False):
    """A boot image with an AVB footer like Google's: a property with the build fingerprint and a
    hash descriptor whose digest matches the image, unless Magisk 'patched' it afterwards."""
    import hashlib
    body = bytearray(8192)
    body[:8] = b"ANDROID!"
    struct.pack_into("<II", body, 8, 0 if partition == "init_boot" else 64, 64)
    struct.pack_into("<I", body, 40, 4)
    salt = b"\x01" * 32
    digest = hashlib.sha256(salt + bytes(body)).digest()
    if patched:
        body[100] = 0x4d  # the patch changes the bytes but keeps the footer
    name = partition.encode()
    hash_body = (struct.pack(">Q", len(body)) + b"sha256".ljust(32, b"\0")
                 + struct.pack(">IIII", len(name), len(salt), len(digest), 0) + b"\0" * 60 + name + salt + digest)
    hash_body += b"\0" * (-len(hash_body) % 8)
    key = f"com.android.build.{partition}.fingerprint".encode()
    value = f"google/{product}/{product}:17/{build}/123:user/release-keys".encode()
    prop_body = struct.pack(">QQ", len(key), len(value)) + key + b"\0" + value + b"\0"
    prop_body += b"\0" * (-len(prop_body) % 8)
    descriptors = (struct.pack(">QQ", 0, len(prop_body)) + prop_body
                   + struct.pack(">QQ", 2, len(hash_body)) + hash_body)
    header = bytearray(256)
    header[:4] = b"AVB0"
    struct.pack_into(">QQ", header, 12, 0, len(descriptors))
    struct.pack_into(">QQ", header, 96, 0, len(descriptors))
    vbmeta = bytes(header) + descriptors
    footer = bytearray(64)
    footer[:4] = b"AVBf"
    struct.pack_into(">QQQ", footer, 12, len(body), len(body), len(vbmeta))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(body) + vbmeta + bytes(footer))
    return path


def test_the_footer_tells_model_build_partition_and_whether_it_is_untouched(images):
    original = pixel_images.read_firmware(avb_image(images / "o.img"))
    assert (original["product"], original["build_id"], original["partition"], original["stock"]) == \
        ("cheetah", BUILD, "init_boot", True)
    assert pixel_images.read_firmware(avb_image(images / "p.img", patched=True))["stock"] is False
    assert pixel_images.read_firmware(image(images / "plain.img")) is None


def test_import_reads_the_model_and_refuses_what_disagrees(images):
    original, patched = avb_image(images / "o.img"), avb_image(images / "p.img", patched=True)
    row = pixel_images.import_pair(original=str(original), patched=str(patched), made_on="2B141FDH30094C")
    assert (row["product"], row["build_id"], row["firmware_read"], row["made_on"]) == \
        ("cheetah", BUILD, True, ["2B141FDH30094C"])
    with pytest.raises(pixel_images.ImageError, match="model cheetah, not husky"):
        pixel_images.import_pair("husky", original=str(original), patched=str(patched))
    other = avb_image(images / "other.img", build="CP3A.261005.002.A1", patched=True)
    with pytest.raises(pixel_images.ImageError, match="not from this original"):
        pixel_images.import_pair(original=str(original), patched=str(other))
    with pytest.raises(pixel_images.ImageError, match="not an untouched factory image"):
        pixel_images.import_pair(original=str(patched), patched=str(patched))
    with pytest.raises(pixel_images.ImageError, match="not a Magisk patch"):
        pixel_images.import_pair(original=str(original), patched=str(avb_image(images / "copy.img")))


def test_a_folder_is_imported_by_what_the_images_say_not_their_names(images):
    root = images / "archive"
    avb_image(root / "7pro" / "original" / "init_boot.img")
    avb_image(root / "7pro" / "original" / "boot.img", partition="boot")  # no patch for it: just an original
    for serial in ("2B141FDH30094C", "28251FDH300HW2"):  # the same patch, made on two phones
        avb_image(root / "7pro" / "patched" / serial / "magisk_patched.img", patched=True)
    avb_image(root / "lonely" / "patched.img", build="CP3A.261005.002.A1", patched=True)
    image(root / "unknown.img")
    result = pixel_images.import_folder(root)
    assert len(result["imported"]) == 1 and result["originals"] == 2
    assert sorted(pixel_images.listing()[0]["made_on"]) == ["28251FDH300HW2", "2B141FDH30094C"]
    assert sorted(item["file"] for item in result["skipped"]) == ["lonely/patched.img", "unknown.img"]
    again = pixel_images.import_folder(root)
    assert not again["imported"] and len(again["already"]) == 1
    with pytest.raises(pixel_images.ImageError):
        pixel_images.import_folder(Path("relative"))
