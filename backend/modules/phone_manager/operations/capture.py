"""Facebook backup capture: copies one Android user's Facebook app data off the phone.

Ported from Hybrid's `FacebookRestore.backup_work`, producing the same archive format. Facebook's
data on the phone is never written, but the phone is disturbed while this runs:

- ADB is restarted as root (rooted debugging must be allowed) and back afterwards. A Wi-Fi
  debugging connection drops when ADB restarts, so a capture needs the phone on USB.
- Every running secondary user is stopped, so the target user's Facebook can be stopped and
  copied consistently; their accounts go offline meanwhile.

Afterwards the phone is put back: the users that were running are started again and the user that
was on screen is switched back to. Anything that could not be put back is reported as a warning.
No user is started again while ADB is still root (the rule in `android_devices.ensure_not_rooted`):
the target user is started only to copy its data, with Facebook stopped.

Runs in its own worker process (see `run_worker`), holding the phone's maintenance reservation.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import secrets
import shlex
import shutil
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from backend.services.adb_client import FACEBOOK_PACKAGE, AdbClient, AdbError

PACKAGE = FACEBOOK_PACKAGE
TOPS = ("app_gatekeepers", "app_light_prefs", "databases", "files", "shared_prefs")
MAX_BYTES = 512 * 1024 ** 2
MAX_ENTRIES = 20000
MAX_COMPRESSED = 128 * 1024 ** 2
ARCHIVE_NAME = "backup.tar.gz"
RESULT_NAME = "result.json"
ROOT_WAIT_S = 12.0
SWITCH_WAIT_S = 30.0

Progress = Callable[[str, str], None]


class CaptureFailed(Exception):
    """A reason the capture stopped, written for the person who started it."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _is_root(client: AdbClient, serial: str) -> bool:
    return "uid=0(root)" in client.shell(serial, "id")


def _wait_root(client: AdbClient, serial: str, wanted: bool) -> bool:
    deadline = time.monotonic() + ROOT_WAIT_S
    while time.monotonic() < deadline:
        try:
            if _is_root(client, serial) == wanted:
                return True
        except AdbError:
            pass  # adbd is restarting
        time.sleep(0.3)
    return False


@contextmanager
def rooted(client: AdbClient, serial: str, warnings: list[str]):
    """ADB as root for the duration, then back as it was."""
    if _is_root(client, serial):
        yield
        return
    try:
        client.set_adb_root(serial, True)
    except AdbError as exc:
        raise CaptureFailed("ADB root is required. On LineageOS, turn on Developer options → Rooted debugging, "
                            f"then try again. ({exc})") from exc
    if not _wait_root(client, serial, True):
        raise CaptureFailed("ADB root is required. On LineageOS, turn on Developer options → Rooted debugging, then try again.")
    try:
        yield
    finally:
        try:
            client.set_adb_root(serial, False)
            if not _wait_root(client, serial, False):
                warnings.append("ADB may still be running as root; reconnect the phone before using it.")
        except AdbError as exc:
            warnings.append(f"ADB could not be switched back from root: {exc}")


def _running_users(client: AdbClient, serial: str) -> set[int]:
    return {user.user_id for user in client.users(serial) if user.running and user.user_id != 0}


def _unlocked(client: AdbClient, serial: str, user_id: int) -> bool:
    return f"User #{user_id}: state=RUNNING_UNLOCKED" in client.shell(serial, "dumpsys", "activity", "users")


def _switch_to(client: AdbClient, serial: str, user_id: int) -> None:
    if client.current_user(serial) == user_id:
        return
    client.switch_user(serial, user_id)
    deadline = time.monotonic() + SWITCH_WAIT_S
    while time.monotonic() < deadline:
        if client.current_user(serial) == user_id:
            return
        time.sleep(0.3)
    raise CaptureFailed(f"The phone did not switch to user {user_id}.")


def _phone_free_bytes(client: AdbClient, serial: str) -> int | None:
    for line in client.shell(serial, "df", "-k", "/data/local/tmp").splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[3].isdigit():
            return int(parts[3]) * 1024
    return None


def _repackage(source: Path, destination: Path) -> None:
    """Hybrid's archive format: one gzip tar with entries under data/data/<package>/. A unique gzip
    name keeps every capture a separate version, even when nothing changed."""
    total = 0
    with open(destination, "wb") as raw:
        os.chmod(destination, 0o600)
        with gzip.GzipFile(filename=secrets.token_hex(16), fileobj=raw, mode="wb") as gz, \
                tarfile.open(fileobj=gz, mode="w|") as out, tarfile.open(source) as tar:
            for index, item in enumerate(tar):
                name = item.name.lstrip("./")
                if (index >= MAX_ENTRIES or not (item.isfile() or item.isdir())
                        or name.startswith("/") or ".." in Path(name).parts):
                    raise CaptureFailed("The backup has unsupported files or too many entries.")
                total += item.size
                if total > MAX_BYTES:
                    raise CaptureFailed("The backup is larger than 512 MiB.")
                item.name = f"data/data/{PACKAGE}/{name}"
                out.addfile(item, tar.extractfile(item) if item.isfile() else None)
    if destination.stat().st_size > MAX_COMPRESSED:
        raise CaptureFailed("The compressed backup is larger than the library's 128 MiB limit.")
    with tarfile.open(destination) as check:
        if not any(member.isfile() for member in check):
            raise CaptureFailed("The backup has no app files.")


def copy_out(client: AdbClient, serial: str, user_id: int, work: Path, archive: Path, progress: Progress,
             *, allow_empty: bool = False) -> bool:
    """Copies the user's Facebook data (already running, as root) into `archive`, verified against
    the phone. Facebook is force-stopped first. With `allow_empty`, a user without any data
    returns False instead of failing; otherwise True once the archive is written."""
    data_dir = f"/data/user/{user_id}/{PACKAGE}"
    remote = f"/data/local/tmp/pm-copy-{secrets.token_hex(16)}"
    size = int(client.shell(serial, "du", "-sk", data_dir).split()[0]) * 1024
    if size > MAX_BYTES:
        raise CaptureFailed("Facebook's data for this user is larger than 512 MiB.")
    if shutil.disk_usage(work).free < size * 2 + 512 * 1024 ** 2:
        raise CaptureFailed("Not enough free disk space on this PC for the backup.")
    free = _phone_free_bytes(client, serial)
    if free is None or free < size + 64 * 1024 ** 2:
        raise CaptureFailed("Not enough free space on the phone to stage the backup.")
    client.shell(serial, "am", "force-stop", "--user", str(user_id), PACKAGE)
    client.shell(serial, "sync")
    # One quoted argument: `adb shell` joins its arguments with spaces (see identities.phone_reader).
    present = [name for name in TOPS if client.shell(
        serial, "sh -c " + shlex.quote(f"test -d {shlex.quote(data_dir + '/' + name)} && echo yes || true")).strip() == "yes"]
    if not present:
        if allow_empty:
            return False
        raise CaptureFailed("No Facebook app data was found for this user.")
    client.shell(serial, "mkdir", "-m", "700", remote)
    try:
        client.shell(serial, "tar", "-cf", f"{remote}/app.tar", "-C", data_dir, *present, timeout=180)
        local = work / f"app-{secrets.token_hex(4)}.tar"
        progress("transferring", "Copying the data to this PC")
        client.pull(serial, f"{remote}/app.tar", str(local))
        local.chmod(0o600)
        if _sha256(local) != client.shell(serial, "sha256sum", f"{remote}/app.tar").split()[0]:
            raise CaptureFailed("The copy from the phone did not match; nothing was saved.")
        progress("packing", "Packing the backup")
        try:
            _repackage(local, archive)
        finally:
            local.unlink(missing_ok=True)
    finally:
        try:
            client.shell(serial, "rm", "-rf", remote)
        except AdbError:
            pass  # a leftover staging folder under /data/local/tmp holds no account data of its own
    return True


def capture(client: AdbClient, serial: str, user_id: int, out_dir: Path, progress: Progress, *,
            expected_user_serial: int | None = None) -> dict[str, Any]:
    """Captures user `user_id`'s Facebook data into `out_dir/backup.tar.gz`; returns what was captured
    and any warnings about putting the phone back."""
    if not isinstance(user_id, int) or user_id < 1:
        raise CaptureFailed("Choose a secondary Android user; the main user (0) is not backed up.")
    progress("checking", "Checking the phone")
    users = {user.user_id: user for user in client.users(serial)}
    if user_id not in users:
        raise CaptureFailed(f"User {user_id} no longer exists on the phone.")
    user_serial = client.user_serials(serial).get(user_id)
    if expected_user_serial is not None and user_serial != expected_user_serial:
        raise CaptureFailed(f"User {user_id} changed since the phone was scanned. Scan the phone again.")
    if not client.package_installed(serial, user_id, PACKAGE):
        raise CaptureFailed("Facebook is not installed for this user.")
    was_current = client.current_user(serial)
    was_running = _running_users(client, serial)
    warnings: list[str] = []
    archive = out_dir / ARCHIVE_NAME

    try:
        with rooted(client, serial, warnings), tempfile.TemporaryDirectory(prefix="pm-capture-", dir=out_dir) as work:
            try:
                progress("switching", "Switching the phone to the main user")
                _switch_to(client, serial, 0)
                progress("stopping", "Stopping the phone's other users")
                for other in sorted(_running_users(client, serial)):
                    client.stop_user(serial, other)
                still = _running_users(client, serial)
                if still:
                    raise CaptureFailed(f"Users {sorted(still)} could not be stopped.")
                progress("starting", f"Starting user {user_id}")
                client.start_user(serial, user_id)
                if not _unlocked(client, serial, user_id):
                    raise CaptureFailed("Unlock this user on the phone, then try again.")
                progress("copying", "Stopping Facebook and copying its data")
                copy_out(client, serial, user_id, Path(work), archive, progress)
            finally:
                if user_id not in was_running:
                    try:
                        client.stop_user(serial, user_id)
                    except AdbError as exc:
                        warnings.append(f"User {user_id} could not be stopped again: {exc}")
    except Exception as exc:
        archive.unlink(missing_ok=True)
        failure: Exception | None = exc
    else:
        failure = None
    warnings += leave_phone(client, serial, was_running, was_current, progress)
    if failure is not None:
        if warnings and isinstance(failure, (CaptureFailed, AdbError)):
            raise CaptureFailed(f"{failure} Afterwards: {'; '.join(warnings)}") from failure
        raise failure

    return {"user_id": user_id, "user_name": users[user_id].name, "user_serial": user_serial,
            "size": archive.stat().st_size, "warnings": warnings}


def leave_phone(client: AdbClient, serial: str, was_running: set[int], was_current: int | None,
                progress: Progress) -> list[str]:
    """After a maintenance operation: puts the phone back as it was, unless ADB still runs as root.
    The rule: no Android user is used while ADB runs as root. If it still is (it was before the
    operation, or switching back failed), the users stay stopped and the warning says why."""
    try:
        still_root = _is_root(client, serial)
    except AdbError:
        still_root = True  # can't tell; don't start anyone
    if still_root:
        return ["ADB is still running as root, so the phone's users were left stopped. Turn off Rooted "
                "debugging or reconnect the phone; queued jobs start the users they need."]
    return _put_back(client, serial, was_running, was_current, progress)


def _put_back(client: AdbClient, serial: str, was_running: set[int], was_current: int | None,
              progress: Progress) -> list[str]:
    """Starts the users that were running and returns to the user that was on screen."""
    progress("restoring", "Putting the phone back as it was")
    warnings = []
    for user_id in sorted(was_running):
        try:
            if user_id not in _running_users(client, serial):
                client.start_user(serial, user_id)
        except AdbError as exc:
            warnings.append(f"User {user_id} could not be started again: {exc}")
    if was_current not in (None, 0):
        try:
            _switch_to(client, serial, was_current)
        except (AdbError, CaptureFailed) as exc:
            warnings.append(f"The phone could not switch back to user {was_current}: {exc}")
    return warnings


# --- worker process ---------------------------------------------------------------------------------

def write_result(out_dir: Path, result: dict[str, Any]) -> None:
    """The worker's outcome, written last and atomically: a restarted backend trusts only this file."""
    tmp = out_dir / (RESULT_NAME + ".tmp")
    tmp.write_text(json.dumps(result), encoding="utf-8")
    tmp.replace(out_dir / RESULT_NAME)


def read_result(out_dir: Path) -> dict[str, Any] | None:
    try:
        result = json.loads((out_dir / RESULT_NAME).read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else None
    except (OSError, ValueError):
        return None


def run_worker(argv: list[str] | None = None, client: AdbClient | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phone Manager backup capture worker")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--user-serial", type=int)
    args = parser.parse_args(argv)
    out_dir = Path(args.out)

    def progress(stage: str, message: str) -> None:
        # The backend may have restarted and closed this pipe; the work goes on and result.json
        # still reports the outcome.
        try:
            print(json.dumps({"event": "progress", "stage": stage, "message": message}), flush=True)
        except (OSError, ValueError):
            try:
                sys.stdout = open(os.devnull, "w")
            except OSError:
                pass

    try:
        origin = capture(client or AdbClient(), args.serial, args.user, out_dir, progress,
                         expected_user_serial=args.user_serial)
        write_result(out_dir, {"status": "succeeded", "origin": origin})
        return 0
    except CaptureFailed as exc:
        write_result(out_dir, {"status": "failed", "error": str(exc)})
    except AdbError as exc:
        write_result(out_dir, {"status": "failed", "error": f"The phone stopped answering: {exc}"})
    except Exception as exc:  # noqa: BLE001 — the reason is reported, never swallowed
        write_result(out_dir, {"status": "failed", "error": f"Unexpected error: {type(exc).__name__}: {exc}"})
    return 1


if __name__ == "__main__":
    sys.exit(run_worker())
