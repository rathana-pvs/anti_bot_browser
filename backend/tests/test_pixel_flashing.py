"""Rooting and unrooting a Pixel writes only a checked pair's image, to the running slot, and only
after the phone and its bootloader both confirm the model, build, unlocked state and slot."""
import pytest

from backend.core.resources import phone_reservations
from backend.modules.phone_manager import flashing, pixel_images
from backend.services.adb_client import AdbError
from backend.tests.test_pixel_images import BUILD, SERIAL, avb_image, images  # noqa: F401  (fixture)


class Phone:
    """ADB on a phone that reboots into the bootloader and back."""

    def __init__(self, product="cheetah", build=BUILD, locked="0", slot="_a", connection="usb", boots=True):
        self.props = {"manufacturer": "Google", "product": product, "build_id": build, "android_version": "17",
                      "slot": slot, "flash_locked": locked,
                      "fingerprint": f"google/{product}/{product}:17/{build}/123:user/release-keys"}
        self.connection, self.boots = connection, boots
        self.in_android, self.su = True, False
        self.calls = []

    def devices(self):
        return [{"serial": SERIAL, "state": "device", "connection": self.connection}] if self.in_android else []

    def shell(self, serial, command):
        if not self.in_android:
            raise AdbError("device not found")
        if command == "getprop sys.boot_completed":
            return "1\n"
        return "\n".join(f"{key}={value}" for key, value in self.props.items())

    def root_signs(self, serial):
        # The Magisk app stays installed either way; only su means rooted.
        return {"rooted": True, "reasons": ["Magisk", "su"] if self.su else ["Magisk"]}

    def reboot_bootloader(self, serial):
        self.calls.append("reboot bootloader")
        self.in_android = False


class Bootloader:
    def __init__(self, phone, product="cheetah", unlocked="yes", slot="a"):
        self.phone, self.vars = phone, {"product": product, "unlocked": unlocked, "current-slot": slot}
        self.binary = "/usr/bin/fastboot"
        self.flashed = []

    def devices(self):
        return [] if self.phone.in_android else [SERIAL]

    def getvar(self, serial, name):
        return self.vars[name]

    def flash(self, serial, partition, path):
        self.flashed.append((partition, open(path, "rb").read()))

    def reboot(self, serial):
        self.phone.in_android = self.phone.boots
        if self.flashed:
            self.phone.su = self.flashed[-1][1] == self.patched


def saved_pair(root):
    original = avb_image(root / "o.img")
    patched = avb_image(root / "p.img", patched=True)
    return pixel_images.import_pair(original=str(original), patched=str(patched)), patched.read_bytes()


def flash(images, action="root", phone=None, bootloader=None):
    pair, patched = saved_pair(images)
    phone = phone or Phone()
    bootloader = bootloader or Bootloader(phone)
    bootloader.patched = patched
    job = flashing.start(SERIAL, pair["id"], action, client=phone, fastboot=bootloader,
                         sleep=lambda _s: None, background=False)
    return job, phone, bootloader, pair


def test_root_writes_the_patch_to_the_running_slot_and_unroot_writes_the_original(images):
    job, phone, bootloader, pair = flash(images)
    assert job["state"] == "done" and job["rooted"] is True and job["warning"] is None
    assert bootloader.flashed[0][0] == "init_boot_a"
    assert flashing.last_flash(SERIAL)["action"] == "root"
    assert phone_reservations.holder(SERIAL) is None

    job = flashing.start(SERIAL, pair["id"], "unroot", client=phone, fastboot=bootloader,
                         sleep=lambda _s: None, background=False)
    assert job["state"] == "done" and job["rooted"] is False
    assert bootloader.flashed[-1][1] == pixel_images.image_path(pair["original"]).read_bytes()


@pytest.mark.parametrize("phone,message", [
    (Phone(build="CP3A.261005.002.A1"), "the pair is for"),
    (Phone(locked="1"), "locked"),
    (Phone(connection="wifi"), "USB"),
    (Phone(product="husky"), "the pair is for"),
])
def test_nothing_happens_when_android_says_the_phone_does_not_fit(images, phone, message):
    pair, _ = saved_pair(images)
    with pytest.raises(flashing.FlashError, match=message):
        flashing.start(SERIAL, pair["id"], "root", client=phone, fastboot=Bootloader(phone), background=False)
    assert phone.calls == [] and phone_reservations.holder(SERIAL) is None


@pytest.mark.parametrize("vars,message", [
    ({"product": "husky"}, "not cheetah"), ({"unlocked": "no"}, "locked"), ({"slot": "b"}, "active slot"),
])
def test_the_bootloader_must_agree_or_nothing_is_written_and_the_phone_goes_back(images, vars, message):
    phone = Phone()
    job, phone, bootloader, _ = flash(images, phone=phone, bootloader=Bootloader(phone, **vars))
    assert job["state"] == "failed" and message in job["error"] and "Nothing was written" in job["error"]
    assert bootloader.flashed == [] and phone.in_android


def test_a_busy_phone_or_a_changed_image_is_refused(images):
    pair, _ = saved_pair(images)
    phone_reservations.acquire(SERIAL, "post:busy")
    with pytest.raises(flashing.FlashError, match="busy"):
        flashing.start(SERIAL, pair["id"], "root", client=Phone(), fastboot=Bootloader(Phone()), background=False)
    phone_reservations.release(SERIAL)
    path = pixel_images.image_path(pair["patched"])
    path.write_bytes(path.read_bytes()[:-1] + b"\x07")
    with pytest.raises(flashing.FlashError, match="Import it again"):
        flashing.start(SERIAL, pair["id"], "root", client=Phone(), fastboot=Bootloader(Phone()), background=False)


def test_a_phone_that_does_not_start_can_get_its_original_back_from_the_bootloader(images):
    phone = Phone(boots=False)
    job, phone, bootloader, pair = flash(images, phone=phone)
    assert job["state"] == "failed" and "did not finish starting" in job["error"]
    listed = flashing.bootloader_phones(bootloader)
    assert listed[0]["serial"] == SERIAL and listed[0]["can_restore"]
    phone.boots = True
    job = flashing.restore_from_bootloader(SERIAL, client=phone, fastboot=bootloader,
                                           sleep=lambda _s: None, background=False)
    assert job["state"] == "done" and job["action"] == "unroot"
    assert bootloader.flashed[-1][1] == pixel_images.image_path(pair["original"]).read_bytes()


def test_the_bootloader_restore_needs_a_flash_this_app_made(images):
    phone = Phone()
    phone.in_android = False
    with pytest.raises(flashing.FlashError, match="has not flashed this phone"):
        flashing.restore_from_bootloader(SERIAL, client=phone, fastboot=Bootloader(phone), background=False)
