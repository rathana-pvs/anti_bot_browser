"""Rooting and unrooting a Pixel writes only a checked pair's image, to the running slot, and only
after the phone and its bootloader both confirm the model, build, unlocked state and slot."""
import subprocess
import zipfile

import pytest

from backend.core.resources import phone_reservations
from backend.modules.phone_manager import flashing, magisk_apk, pixel_images
from backend.services.adb_client import AdbError
from backend.tests.test_pixel_images import BUILD, SERIAL, avb_image, images  # noqa: F401  (fixture)


class Phone:
    """ADB on a phone that reboots into the bootloader and back."""

    def __init__(self, product="cheetah", build=BUILD, locked="0", slot="_a", connection="usb", boots=True,
                 magisk=31100):
        self.props = {"manufacturer": "Google", "product": product, "build_id": build, "android_version": "17",
                      "slot": slot, "flash_locked": locked,
                      "fingerprint": f"google/{product}/{product}:17/{build}/123:user/release-keys"}
        self.connection, self.boots = connection, boots
        self.in_android, self.su = True, False
        self.magisk, self.installed_apk = magisk, None  # the Magisk app's version code, None when absent
        self.calls = []

    def devices(self):
        return [{"serial": SERIAL, "state": "device", "connection": self.connection}] if self.in_android else []

    def shell(self, serial, command):
        if not self.in_android:
            raise AdbError("device not found")
        if command == "getprop sys.boot_completed":
            return "1\n"
        if command == f"pm list packages --user 0 --show-versioncode {magisk_apk.PACKAGE}":
            return f"package:{magisk_apk.PACKAGE} versionCode:{self.magisk}\n" if self.magisk else ""
        if command == f"pm path --user 0 {magisk_apk.PACKAGE}":
            return "package:/data/app/~~x==/com.topjohnwu.magisk-y==/base.apk\n" if self.magisk else ""
        return "\n".join(f"{key}={value}" for key, value in self.props.items())

    def root_signs(self, serial):
        # The Magisk app stays installed either way; only su means rooted.
        return {"rooted": True, "reasons": ["Magisk", "su"] if self.su else ["Magisk"]}

    def install_apk(self, serial, user_id, apk):
        self.calls.append(f"install user {user_id}")
        self.installed_apk = open(apk, "rb").read()
        self.magisk = magisk_apk.read_apk(apk)["version_code"]

    def pull(self, serial, remote, local):
        self.calls.append(f"pull {remote}")
        magisk_zip(local, code=self.magisk)

    def reboot_bootloader(self, serial):
        self.calls.append("reboot bootloader")
        self.in_android = False


def magisk_zip(path, code=31100):
    with zipfile.ZipFile(path, "w") as apk:
        for name in magisk_apk.REQUIRED:
            body = f"MAGISK_VER='{code / 1000:.1f}'\nMAGISK_VER_CODE={code}\n" if name.endswith("util_functions.sh") else "x"
            apk.writestr(name, body)
    return path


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


@pytest.mark.parametrize("product,partition", [("raven", "boot"), ("husky", "init_boot")])
@pytest.mark.parametrize("action", ["root", "unroot"])
def test_flash_accepts_same_model_build_family_suffix_difference(images, product, partition, action):
    original = avb_image(images / "o.img", product=product, build="CP3A.261005.002.A1", partition=partition)
    patched = avb_image(images / "p.img", product=product, build="CP3A.261005.002.A1",
                        partition=partition, patched=True)
    pair = pixel_images.import_pair(original=str(original), patched=str(patched))
    phone = Phone(product=product, build="CP3A.261005.005.B2", slot="_b")
    bootloader = Bootloader(phone, product=product, slot="b")
    bootloader.patched = patched.read_bytes()
    job = flashing.start(SERIAL, pair["id"], action, client=phone, fastboot=bootloader,
                         sleep=lambda _: None, background=False)
    assert job["state"] == "done"
    assert bootloader.flashed[0][0] == partition + "_b"
    assert any("Accepted build-family match" in step["text"] for step in job["steps"])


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


@pytest.mark.parametrize("listing", [
    "PIXEL123\tfastboot\n",
    "  PIXEL123 fastboot usb:1-5.7.2\nOTHERPHONE fastboot\n",
])
def test_fastboot_device_listing_accepts_transport_details(monkeypatch, listing):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, listing, ""))
    assert SERIAL in flashing.Fastboot("/platform-tools/fastboot").devices()


def test_fastboot_reports_usb_permissions_instead_of_an_empty_list(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a[0], 0, "no permissions\tfastboot\n", ""))
    with pytest.raises(flashing.FlashError, match="USB/udev permissions"):
        flashing.Fastboot("/platform-tools/fastboot").devices()


@pytest.mark.parametrize("original", [None, "/opt/system-libs"])
def test_frozen_fastboot_uses_system_libraries(monkeypatch, original):
    monkeypatch.setattr(flashing.sys, "frozen", True, raising=False)
    monkeypatch.setattr(flashing.sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI-backend")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    if original:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    calls = []

    def run(args, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    flashing.Fastboot("/platform-tools/fastboot").devices()
    assert calls[0]["env"].get("LD_LIBRARY_PATH") == original
    assert "LD_LIBRARY_PATH_ORIG" not in calls[0]["env"]
    assert flashing.os.environ["LD_LIBRARY_PATH"] == "/tmp/_MEI-backend"


def test_development_fastboot_preserves_the_library_environment(monkeypatch):
    monkeypatch.setattr(flashing.sys, "frozen", False, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/development-libs")
    assert flashing._fastboot_environment()["LD_LIBRARY_PATH"] == "/opt/development-libs"


def test_fastboot_prefers_the_configured_adb_platform_tools(monkeypatch, tmp_path):
    fastboot = tmp_path / "fastboot"
    fastboot.touch(mode=0o755)
    monkeypatch.delenv("FASTBOOT_PATH", raising=False)
    monkeypatch.setattr(flashing, "adb_path", lambda: str(tmp_path / "adb"))
    monkeypatch.setattr(flashing.shutil, "which", lambda _: "/usr/bin/fastboot")
    assert flashing.fastboot_path() == str(fastboot)


@pytest.mark.parametrize("reply", ["product: husky\n", "(bootloader) product: husky\n"])
def test_fastboot_reads_bootloader_variables_from_stderr(monkeypatch, reply):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, "", reply)

    monkeypatch.setattr(subprocess, "run", run)
    assert flashing.Fastboot("/platform-tools/fastboot").getvar(SERIAL, "product") == "husky"
    assert calls[0][0] == ["/platform-tools/fastboot", "-s", SERIAL, "getvar", "product"]
    assert calls[0][1]["timeout"] == flashing.DETECTION_TIMEOUT_S


@pytest.mark.parametrize("listing_fails", [False, True])
def test_root_continues_when_the_selected_phone_answers_but_enumeration_misses_it(images, listing_fails):
    class MissingFromListing(Bootloader):
        def devices(self):
            if listing_fails:
                raise flashing.FlashError("Enumeration temporarily unavailable")
            return ["OTHERPHONE"]

    phone = Phone()
    bootloader = MissingFromListing(phone)
    job, _, bootloader, _ = flash(images, phone=phone, bootloader=bootloader)
    assert job["state"] == "done"
    assert bootloader.flashed[0][0] == "init_boot_a"


def test_direct_detection_does_not_bypass_the_model_check(images):
    phone = Phone()
    bootloader = Bootloader(phone, product="husky")
    bootloader.devices = lambda: []
    job, _, bootloader, _ = flash(images, phone=phone, bootloader=bootloader)
    assert job["state"] == "failed" and "not cheetah" in job["error"]
    assert not bootloader.flashed and phone.in_android


def test_detection_failure_preserves_the_error_and_never_flashes_another_phone(images):
    class Unreachable(Bootloader):
        def devices(self):
            raise flashing.FlashError("USB permission denied")

        def getvar(self, serial, name):
            assert serial == SERIAL
            raise flashing.FlashError("fastboot timed out")

    phone = Phone()
    bootloader = Unreachable(phone)
    job, _, bootloader, _ = flash(images, phone=phone, bootloader=bootloader)
    assert job["state"] == "failed"
    assert "USB permission denied" in job["error"] and "Nothing was written" in job["error"]
    assert not bootloader.flashed
    assert phone_reservations.holder(SERIAL) is None


def test_root_installs_the_saved_magisk_app_first_on_a_phone_without_it(images):
    magisk_apk.save(magisk_zip(images / "Magisk-v31.1.apk"), "imported")
    phone = Phone(magisk=None)
    job, phone, bootloader, _ = flash(images, phone=phone)
    assert job["state"] == "done" and job["rooted"] is True
    assert phone.calls[:2] == ["install user 0", "reboot bootloader"]
    assert phone.installed_apk == (pixel_images.IMAGE_DIR / "magisk.apk").read_bytes()
    assert "Installed Magisk 31.1" in [step["text"] for step in job["steps"]]


def test_root_is_refused_before_anything_when_the_phone_and_the_library_have_no_magisk(images):
    phone = Phone(magisk=None)
    pair, _ = saved_pair(images)
    with pytest.raises(flashing.FlashError, match="no Magisk app"):
        flashing.start(SERIAL, pair["id"], "root", client=phone, fastboot=Bootloader(phone), background=False)
    assert phone.calls == [] and phone_reservations.holder(SERIAL) is None


def test_a_phone_with_magisk_is_not_reinstalled_and_its_app_is_kept_for_other_phones(images):
    job, phone, bootloader, _ = flash(images)
    assert job["state"] == "done"
    assert not any(call.startswith("install") for call in phone.calls)
    assert magisk_apk.saved()["version_code"] == 31100 and magisk_apk.saved()["origin"] == f"phone {SERIAL}"


def test_unroot_neither_needs_nor_installs_magisk(images):
    phone = Phone(magisk=None)
    job, phone, _, _ = flash(images, action="unroot", phone=phone)
    assert job["state"] == "done" and phone.installed_apk is None


def test_only_a_newer_magisk_replaces_the_saved_one_and_other_apks_are_refused(images):
    assert magisk_apk.save(magisk_zip(images / "new.apk", 31100), "imported")["kept_new"]
    assert not magisk_apk.save(magisk_zip(images / "old.apk", 30700), "imported")["kept_new"]
    assert magisk_apk.saved()["version"] == "31.1"
    other = images / "other.apk"
    with zipfile.ZipFile(other, "w") as apk:
        apk.writestr("AndroidManifest.xml", "x")
    with pytest.raises(magisk_apk.ApkError, match="not a Magisk APK"):
        magisk_apk.save(other, "imported")
    (pixel_images.IMAGE_DIR / "magisk.apk").write_bytes(b"changed")
    assert magisk_apk.saved()["intact"] is False
    assert magisk_apk.save(magisk_zip(images / "old.apk", 30700), "imported")["kept_new"]  # a damaged copy is replaced


def test_import_folder_saves_a_magisk_apk_found_beside_the_images(images):
    folder = images / "drop"
    folder.mkdir()
    magisk_zip(folder / "Magisk.apk")
    result = pixel_images.import_folder(folder)
    assert result["magisk"]["version"] == "31.1" and result["magisk"]["kept_new"]


# --- the gallery fix ------------------------------------------------------------------------------

class GalleryPhone(Phone):
    """A phone whose gallery markers property can be set only as root: through su (after a Magisk flash, or
    already there) or through ADB root on a build that allows it."""

    def __init__(self, *args, adb_root=False, takes=True, su_from_start=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.prop, self.adb_root_ok, self.adb_is_root, self.takes = "", adb_root, False, takes
        self.su = su_from_start
        self.root_changes = []

    def su_path(self, serial):
        return "/debug_ramdisk/su" if self.su and self.in_android else None

    def adb_root_possible(self, serial):
        return self.adb_root_ok

    def set_adb_root(self, serial, enabled):
        self.root_changes.append(enabled)
        self.adb_is_root = enabled and self.adb_root_ok

    def shell(self, serial, *command, timeout=None):
        line = " ".join(command)
        if self.in_android and line == f"getprop {flashing.GALLERY_PROP}":
            return self.prop + "\n"
        if self.in_android and line == "id -u":
            return "0\n" if self.adb_is_root else "2000\n"
        as_root = (line.startswith("/debug_ramdisk/su -c ") and self.su) or self.adb_is_root
        if self.in_android and f"setprop {flashing.GALLERY_PROP} false" in line:
            self.calls.append("setprop as root" if as_root else "setprop refused")
            if as_root and self.takes:
                self.prop = "false"
            return ""
        return super().shell(serial, line)


def gallery(images, phone, bootloader=None, with_pair=True):
    if with_pair:
        _, patched = saved_pair(images)
    bootloader = bootloader or Bootloader(phone)
    if with_pair:
        bootloader.patched = patched
    job = flashing.start_gallery_fix(SERIAL, client=phone, fastboot=bootloader, sleep=lambda _s: None,
                                     background=False)
    return job, bootloader


def test_a_phone_without_root_is_rooted_for_the_change_and_unrooted_again(images):
    phone = GalleryPhone()
    job, bootloader = gallery(images, phone)
    assert job["state"] == "done" and job["action"] == "gallery" and job["warning"] is None
    assert phone.prop == "false" and phone.calls.count("setprop as root") == 1
    assert [part for part, _ in bootloader.flashed] == ["init_boot_a", "init_boot_a"]
    assert bootloader.flashed[0][1] == bootloader.patched                      # the Magisk patch, then
    assert flashing.last_flash(SERIAL)["action"] == "unroot" and phone.su is False   # the original back
    assert phone_reservations.holder(SERIAL) is None


def test_a_phone_with_su_is_changed_directly_without_flashing(images):
    phone = GalleryPhone(su_from_start=True)
    job, bootloader = gallery(images, phone)
    assert job["state"] == "done" and phone.prop == "false"
    assert bootloader.flashed == [] and phone.su is True   # it was rooted before; it is left so


def test_a_build_that_allows_adb_root_uses_it_and_turns_it_off_again(images):
    phone = GalleryPhone(adb_root=True)
    job, bootloader = gallery(images, phone)
    assert job["state"] == "done" and phone.prop == "false"
    assert phone.root_changes == [True, False] and not phone.adb_is_root
    assert bootloader.flashed == []


def test_an_already_fixed_phone_is_left_alone(images):
    phone = GalleryPhone()
    phone.prop = "false"
    job, bootloader = gallery(images, phone)
    assert job["state"] == "done" and "Already fixed" in job["steps"][0]["text"]
    assert bootloader.flashed == [] and phone.calls == [] and phone_reservations.holder(SERIAL) is None


def test_no_root_and_no_matching_pair_is_refused_before_anything(images):
    phone = GalleryPhone(product="husky")
    with pytest.raises(flashing.FlashError, match="no saved image pair matches"):
        gallery(images, phone, bootloader=Bootloader(phone, product="husky"))
    assert phone.calls == [] and phone_reservations.holder(SERIAL) is None


def test_a_setting_that_does_not_take_fails_but_the_phone_is_still_unrooted(images):
    phone = GalleryPhone(takes=False)
    job, bootloader = gallery(images, phone)
    assert job["state"] == "failed" and "did not take" in job["error"] and "unrooted again" in job["error"]
    assert len(bootloader.flashed) == 2 and flashing.last_flash(SERIAL)["action"] == "unroot" and phone.su is False
    assert phone_reservations.holder(SERIAL) is None


def test_a_busy_phone_is_not_fixed(images):
    phone_reservations.acquire(SERIAL, "post:busy")
    with pytest.raises(flashing.FlashError, match="busy"):
        gallery(images, GalleryPhone())
    phone_reservations.release(SERIAL)
