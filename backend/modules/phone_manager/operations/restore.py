"""Facebook restore: writes a backup's app data into one Android user.

Ported from Hybrid's `FacebookRestore.restore_work`. It overwrites the user's Facebook data, so:

- The archive is checked completely (paths, sizes, entry count, allowed top folders) before the
  phone is touched.
- Before any change, the user's current Facebook data is copied off and verified: the snapshot.
  It is written to the job's folder with `snapshot.json` beside it, so the backend files it as a
  "Before restore" backup whatever happens next, even if this worker dies.
- Every restored file's checksum, owner and SELinux label is checked. If anything fails after the
  first change, the snapshot is written back and checked the same way. If that also fails, the
  result says `rollback_failed` and the backend keeps the phone held for someone to look at.
- `state.json` records each stage before it starts, so an interrupted restore still tells whether
  the user's data was changed.

As for a capture, the phone's other users are stopped while it runs, ADB runs as root, and the
phone is put back afterwards; no user is started again while ADB is still root. Facebook is never
opened and nothing logs in. A user that never finished Android's setup is marked set up, and a user
without Facebook gets it from the copy already on the phone (`pm install-existing`), before the
restore writes anything; a phone with no Facebook at all is refused.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import sys
import tarfile
import tempfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

from backend.modules.phone_manager.operations import capture as capture_op
from backend.modules.phone_manager.operations.capture import (
    MAX_BYTES, MAX_ENTRIES, PACKAGE, TOPS, CaptureFailed, Progress, _running_users, _sha256, _switch_to,
    _unlocked, leave_phone, read_result, rooted, write_result,
)
from backend.services.adb_client import SuClient, AdbClient, AdbError

SOURCE_NAME = "source.tar.gz"
SNAPSHOT_NAME = "snapshot.tar.gz"
SNAPSHOT_META = "snapshot.json"
STATE_NAME = "state.json"
PREFIX = f"data/data/{PACKAGE}/"
CONTEXT_RE = re.compile(r"u:object_r:app_data_file:s0(?::c\d+(?:,c\d+)*)?")
VERIFY_BATCH = 30
STAGING = ".pm-restore"  # inside the app's data folder, never one of TOPS

__all__ = ["ArchiveInvalid", "RestoreFailed", "RollbackFailed", "check_archive", "restore", "read_result", "read_state",
           "read_snapshot", "run_worker"]


class RestoreFailed(CaptureFailed):
    """A reason the restore stopped, written for the person who started it."""


class ArchiveInvalid(RestoreFailed):
    """The backup file itself is unusable (not a valid backup), found before the phone is touched."""


class RollbackFailed(RestoreFailed):
    """The restore failed after changing data, and putting the old data back failed too."""


# --- the archive ------------------------------------------------------------------------------------

class _Limited(io.RawIOBase):
    """Stops a gzip bomb: never reads more than the uncompressed limit plus tar overhead."""

    def __init__(self, stream, limit: int):
        self.stream, self.left = stream, limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self.left <= 0:
            raise ArchiveInvalid("The backup is larger than 512 MiB.")
        data = self.stream.read(min(len(buffer), self.left))
        self.left -= len(data)
        buffer[:len(data)] = data
        return len(data)


def archive_entries(path: Path) -> Iterator[tuple[tarfile.TarFile, tarfile.TarInfo, str]]:
    """Each entry of a Hybrid-format backup, with its path inside the app's data folder. Checked
    as it is read, without extracting anything: only Facebook's own top folders, no absolute or
    parent paths, no links or devices, no file/folder clashes, and Hybrid's size and count limits."""
    seen: set[str] = set()
    files: set[str] = set()
    parents: set[str] = set()
    total = 0
    try:
        with gzip.open(path, "rb") as compressed, \
                tarfile.open(fileobj=io.BufferedReader(_Limited(compressed, MAX_BYTES + 64 * 1024 ** 2)), mode="r|") as source:
            for index, item in enumerate(source):
                if not item.name.startswith(PREFIX):
                    raise ArchiveInvalid("The backup holds files other than Facebook's app data.")
                name = item.name[len(PREFIX):].rstrip("/")
                parts = PurePosixPath(name).parts
                if (not name or name.startswith("/") or ".." in parts or "\\" in name
                        or any(ord(char) < 32 for char in name) or str(PurePosixPath(name)) != name
                        or parts[0] not in TOPS or name in seen or (len(parts) == 1 and not item.isdir())
                        or not (item.isfile() or item.isdir())):
                    raise ArchiveInvalid("The backup has an unsafe or unsupported entry.")
                if any("/".join(parts[:i]) in files for i in range(1, len(parts))) or (item.isfile() and name in parents):
                    raise ArchiveInvalid("The backup has a file and a folder with the same name.")
                if item.isfile():
                    files.add(name)
                parents.update("/".join(parts[:i]) for i in range(1, len(parts)))
                seen.add(name)
                total += item.size
                if index >= MAX_ENTRIES or item.size < 0 or total > MAX_BYTES or len(name) > 1024:
                    raise ArchiveInvalid("The backup exceeds the 512 MiB / 20,000 entry limit.")
                yield source, item, name
    except (tarfile.TarError, EOFError, OSError, zlib.error) as exc:
        raise ArchiveInvalid("The backup is not a valid .tar.gz file, or it is truncated.") from exc


def check_archive(path: Path) -> int:
    """Reads the whole backup once and returns how many files it holds; refuses one without any."""
    count = sum(1 for _source, item, _name in archive_entries(path) if item.isfile())
    if not count:
        raise ArchiveInvalid("The backup has no app files.")
    return count


def build_payload(source: Path, payload: Path, uid: int) -> tuple[dict[str, str], set[str]]:
    """The archive repacked for the phone: paths relative to the app's data folder, owned by the
    app, private modes. Returns each file's checksum by relative path, and the top folders."""
    expected: dict[str, str] = {}
    tops: set[str] = set()
    with open(payload, "wb") as raw:
        os.chmod(payload, 0o600)
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as gz, \
                tarfile.open(fileobj=gz, mode="w|") as out:
            for tar, item, name in archive_entries(source):
                tops.add(name.split("/")[0])
                info = tarfile.TarInfo(name)
                info.uid = info.gid = uid
                info.mtime = item.mtime
                info.mode = 0o700 if item.isdir() or item.mode & 0o100 else 0o600
                if item.isdir():
                    info.type = tarfile.DIRTYPE
                    out.addfile(info)
                    continue
                data = tar.extractfile(item).read()
                info.size = len(data)
                expected[name] = hashlib.sha256(data).hexdigest()
                out.addfile(info, io.BytesIO(data))
    return expected, tops


# --- the job's folder -------------------------------------------------------------------------------

def _write_json(path: Path, value: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def read_state(out_dir: Path) -> dict[str, Any] | None:
    return _read_json(out_dir / STATE_NAME)


def read_snapshot(out_dir: Path) -> dict[str, Any] | None:
    """The snapshot's record once it is verified; None before (or if the user had no data)."""
    meta = _read_json(out_dir / SNAPSHOT_META)
    if not meta or not meta.get("had_data"):
        return meta
    archive = out_dir / SNAPSHOT_NAME
    return meta if archive.is_file() and _sha256(archive) == meta.get("sha256") else None


def _stage(out_dir: Path, stage: str, **fields: Any) -> None:
    _write_json(out_dir / STATE_NAME, {**(read_state(out_dir) or {}), "stage": stage, **fields})


# --- the phone --------------------------------------------------------------------------------------

def _package_uid(client: AdbClient, serial: str, user_id: int) -> int:
    text = client.shell(serial, "pm", "list", "packages", "-U", "--user", str(user_id), PACKAGE)
    match = re.search(rf"^package:{re.escape(PACKAGE)} uid:(\d+)$", text, re.M)
    if not match:
        raise RestoreFailed("Facebook's app ID for this user could not be read.")
    uid = int(match[1])
    if uid // 100000 != user_id or uid % 100000 < 10000:
        raise RestoreFailed("Facebook's app ID for this user is not what Android uses for apps.")
    return uid


def _storage_checked(client: AdbClient, serial: str, data_dir: str, uid: int) -> str:
    """The data folder's SELinux label, after checking the folder belongs to the app."""
    # `adb shell` joins its arguments and the phone's shell splits them again: no spaces or bare
    # brackets in an argument unless it is quoted.
    if client.shell(serial, "stat", "-c", "%u:%g", data_dir).strip().split(":") != [str(uid), str(uid)]:
        raise RestoreFailed("Facebook's data folder is not owned by the app; nothing was changed.")
    context = (client.shell(serial, "ls", "-Zd", data_dir).split() or [""])[0]
    if not CONTEXT_RE.fullmatch(context):
        raise RestoreFailed("Facebook's data folder has an unexpected security label; nothing was changed.")
    return context


def _check_files(client: AdbClient, serial: str, root_dir: str, uid: int, context: str,
                 expected: dict[str, str], tops: set[str]) -> None:
    """Every file under `root_dir` matches its checksum, and everything has the app's owner and label."""
    names = sorted(expected)
    for offset in range(0, len(names), VERIFY_BATCH):
        batch = names[offset:offset + VERIFY_BATCH]
        rows = client.shell(serial, "sha256sum", *(shlex.quote(f"{root_dir}/{name}") for name in batch)).splitlines()
        found = {}
        for row in rows:
            digest, _, path = row.partition(" ")
            found[path.strip().lstrip("*")] = digest
        wrong = [name for name in batch if found.get(f"{root_dir}/{name}") != expected[name]]
        if wrong:
            missing = [name for name in wrong if f"{root_dir}/{name}" not in found]
            raise RestoreFailed(f"A restored file did not match the backup: {', '.join(wrong[:3])}"
                                f"{f' (and {len(wrong) - 3} more)' if len(wrong) > 3 else ''}"
                                f"{'; not found on the phone' if missing == wrong else ''}.")
    _check_owner(client, serial, root_dir, uid, context, tops)


def _check_owner(client: AdbClient, serial: str, root_dir: str, uid: int, context: str, tops: set[str]) -> None:
    for top in sorted(tops):
        path = f"{root_dir}/{top}"
        wrong_owner = client.shell(serial, "find", path, "\\(", "!", "-user", str(uid), "-o", "!", "-group", str(uid), "\\)", "-print")
        labels = client.shell(serial, "find", path, "-exec", "ls", "-Zd", "{}", "+").splitlines()
        if wrong_owner.strip() or any(row.split()[0] != context for row in labels if row.strip()):
            raise RestoreFailed("Restored files have the wrong owner or security label.")


def _write_data(client: AdbClient, serial: str, user_id: int, uid: int, context: str, archive: Path | None,
                work: Path, remote: str, about_to_change) -> int:
    """Replaces the user's Facebook top folders with `archive` (None: removes them, for a user who
    had none). Returns the files written.

    The backup is unpacked into a staging folder inside the app's data folder and checked there
    (checksum, owner, label): Facebook never reads that folder, so something on the phone starting
    Facebook meanwhile (it rewrites `lacrima.xml`, deletes GkBootstrap files) cannot spoil the check,
    and a bad copy fails before the user's data is touched. Then one shell command force-stops
    Facebook, removes its folders and moves the staged ones in (a rename: contents, owner and label
    stay as checked)."""
    data_dir = f"/data/user/{user_id}/{PACKAGE}"
    staging = f"{data_dir}/{STAGING}"
    expected: dict[str, str] = {}
    tops: set[str] = set()
    if archive is not None:
        payload = work / f"payload-{secrets.token_hex(4)}.tar.gz"
        expected, tops = build_payload(archive, payload, uid)
        client.push(serial, str(payload), f"{remote}/payload.tar.gz", timeout=180)
        payload.unlink(missing_ok=True)
    client.shell(serial, "rm", "-rf", staging)
    client.shell(serial, "mkdir", "-m", "700", staging)
    if archive is not None:
        client.shell(serial, "tar", "-xzf", f"{remote}/payload.tar.gz", "-C", staging, timeout=180)
    for top in sorted(tops):
        path = f"{staging}/{top}"
        client.shell(serial, "chown", "-R", f"{uid}:{uid}", path)
        client.shell(serial, "chcon", "-R", context, path)
        client.shell(serial, "find", path, "-type", "d", "-exec", "chmod", "700", "{}", "+")
    _check_files(client, serial, staging, uid, context, expected, tops)
    if client.current_user(serial) == user_id:
        raise RestoreFailed("This user came on screen. Nothing was changed; try again.")
    about_to_change()
    swap = [f"am force-stop --user {int(user_id)} {PACKAGE}",
            "rm -rf " + " ".join(shlex.quote(f"{data_dir}/{top}") for top in TOPS),
            *(f"mv {shlex.quote(f'{staging}/{top}')} {shlex.quote(f'{data_dir}/{top}')}" for top in sorted(tops))]
    # One quoted argument: `adb shell` joins its arguments with spaces (see identities.phone_reader).
    client.shell(serial, "sh -c " + shlex.quote(" && ".join(swap)), timeout=120)
    client.shell(serial, "rm", "-rf", staging)
    # Facebook may run again by now; files it adds get its owner and label, so this check holds.
    _check_owner(client, serial, data_dir, uid, context, tops)
    client.shell(serial, "sync")
    return len(expected)


def _prepare_user(client: AdbClient, serial: str, user_id: int, needs_facebook: bool, progress: Progress,
                  warnings: list[str]) -> None:
    """Readies a user for its first restore: Android's setup marked done, and Facebook added from the
    copy on the phone. Nothing here touches Facebook's data, so a failure leaves the user as it was."""
    from backend.services import android_devices
    if client.setting(serial, "secure", "user_setup_complete", user_id) != "1":
        progress("setting_up", f"Finishing Android's setup for user {user_id}")
        try:
            android_devices.complete_android_user_setup(client, serial, user_id)
        except AdbError as exc:
            warnings.append(f"Android's setup could not be marked done for this user: {exc}")
    if needs_facebook:
        progress("installing", f"Installing Facebook for user {user_id}")
        client.install_existing(serial, user_id, PACKAGE)
        if not client.package_installed(serial, user_id, PACKAGE):
            raise RestoreFailed("Facebook did not install for this user; nothing was restored.")


def restore(client: AdbClient, serial: str, user_id: int, source: Path, out_dir: Path, progress: Progress,
            *, expected_user_serial: int | None = None, save_snapshot: Callable[[], None] | None = None) -> dict[str, Any]:
    """Restores `source` into user `user_id`. Returns what was restored and any warnings about
    putting the phone back; raises RestoreFailed (RollbackFailed) otherwise."""
    if not isinstance(user_id, int) or user_id < 1:
        raise RestoreFailed("Choose a secondary Android user; the main user (0) is never restored.")
    progress("checking", "Checking the backup")
    files = check_archive(source)
    progress("checking", "Checking the phone")
    users = {user.user_id: user for user in client.users(serial)}
    if user_id not in users:
        raise RestoreFailed(f"User {user_id} no longer exists on the phone.")
    user_serial = client.user_serials(serial).get(user_id)
    if expected_user_serial is not None and user_serial != expected_user_serial:
        raise RestoreFailed(f"User {user_id} was removed and created again since the phone was scanned. "
                            "Scan the phone, then choose the user again.")
    needs_facebook = not client.package_installed(serial, user_id, PACKAGE)
    if needs_facebook and not client.package_on_phone(serial, PACKAGE):
        raise RestoreFailed("Facebook is not on this phone at all. Install it for the phone's main user first; "
                            "restore then adds it to each user.")
    was_current = client.current_user(serial)
    was_running = _running_users(client, serial)
    warnings: list[str] = []
    data_dir = f"/data/user/{user_id}/{PACKAGE}"
    remote = f"/data/local/tmp/pm-restore-{secrets.token_hex(16)}"
    _stage(out_dir, "preparing", data_changed=False)
    restored = 0
    had_data = False

    try:
        with rooted(client, serial, warnings) as root, tempfile.TemporaryDirectory(prefix="pm-restore-", dir=out_dir) as work:
            try:
                progress("switching", "Switching the phone to the main user")
                _switch_to(client, serial, 0)
                progress("stopping", "Stopping the phone's other users")
                for other in sorted(_running_users(client, serial)):
                    client.stop_user(serial, other)
                still = _running_users(client, serial)
                if still:
                    raise RestoreFailed(f"Users {sorted(still)} could not be stopped.")
                progress("starting", f"Starting user {user_id}")
                client.start_user(serial, user_id)
                if not _unlocked(client, serial, user_id):
                    raise RestoreFailed("Unlock this user on the phone once, then try again.")
                _prepare_user(client, serial, user_id, needs_facebook, progress, warnings)
                client.shell(serial, "am", "force-stop", "--user", str(user_id), PACKAGE)
                uid = _package_uid(root, serial, user_id)
                context = _storage_checked(root, serial, data_dir, uid)

                progress("snapshot", "Saving this user's current Facebook data first")
                snapshot = out_dir / SNAPSHOT_NAME
                had_data = capture_op.copy_out(root, serial, user_id, Path(work), snapshot, progress, allow_empty=True)
                _write_json(out_dir / SNAPSHOT_META, {
                    "had_data": had_data, "user_id": user_id, "user_serial": user_serial,
                    "sha256": _sha256(snapshot) if had_data else None,
                    "size": snapshot.stat().st_size if had_data else 0})
                if had_data and save_snapshot is not None:
                    save_snapshot()
                _stage(out_dir, "snapshot-saved")

                root.shell(serial, "mkdir", "-m", "700", remote)
                # The push runs as ADB's own user, which is the shell user when root comes through su.
                root.shell(serial, "chown", f"{SuClient.SHELL_UID}:{SuClient.SHELL_UID}", remote)
                changed = False

                def about_to_change():
                    nonlocal changed
                    if user_serial is None or client.user_serials(serial).get(user_id) != user_serial:
                        raise RestoreFailed(f"Android user {user_id} could no longer be verified. The restore did not write any data.")
                    _stage(out_dir, "restoring", data_changed=True)
                    changed = True

                progress("restoring", "Writing the backup into this user")
                try:
                    restored = _write_data(root, serial, user_id, uid, context, source, Path(work), remote, about_to_change)
                except Exception as exc:
                    if not changed:
                        _stage(out_dir, "failed-before-change", data_changed=False)
                        raise
                    progress("rolling-back", "The restore failed; putting the previous data back")
                    try:
                        _write_data(root, serial, user_id, uid, context, snapshot if had_data else None,
                                    Path(work), remote, lambda: None)
                    except Exception as rollback:  # noqa: BLE001
                        _stage(out_dir, "rollback-failed", data_changed=True)
                        raise RollbackFailed(
                            f"The restore failed ({exc}) and putting the previous data back failed too ({rollback}). "
                            "Keep Facebook closed for this user. The previous data is saved as a 'Before restore' backup."
                        ) from exc
                    _stage(out_dir, "rolled-back", data_changed=False)
                    raise RestoreFailed(f"The restore failed, and this user's previous data was put back. ({exc})") from exc
                _stage(out_dir, "verified", data_changed=True)
            finally:
                for command in (("rm", "-rf", remote), ("rm", "-rf", f"{data_dir}/{STAGING}"),
                                ("am", "force-stop", "--user", str(user_id), PACKAGE)):
                    try:
                        root.shell(serial, *command)
                    except AdbError as exc:
                        warnings.append(f"Cleanup on the phone did not finish ({command[0]}): {exc}")
                if user_id not in was_running:
                    try:
                        client.stop_user(serial, user_id)
                    except AdbError as exc:
                        warnings.append(f"User {user_id} could not be stopped again: {exc}")
    except Exception as exc:
        failure: Exception | None = exc
    else:
        failure = None
    warnings += leave_phone(client, serial, was_running, was_current, progress)
    if failure is not None:
        if warnings and isinstance(failure, (CaptureFailed, AdbError)):
            kind = RollbackFailed if isinstance(failure, RollbackFailed) else RestoreFailed
            raise kind(f"{failure} Afterwards: {'; '.join(warnings)}") from failure
        raise failure
    return {"user_id": user_id, "user_name": users[user_id].name, "user_serial": user_serial,
            "files": restored, "archive_files": files, "snapshot": had_data, "warnings": warnings}


# --- worker process ---------------------------------------------------------------------------------

def run_worker(argv: list[str] | None = None, client: AdbClient | None = None, *,
               save_snapshot: Callable[[], None] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phone Manager restore worker")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--user-serial", type=int)
    args = parser.parse_args(argv)
    out_dir = Path(args.out)

    def progress(stage: str, message: str) -> None:
        try:
            print(json.dumps({"event": "progress", "stage": stage, "message": message}), flush=True)
        except (OSError, ValueError):
            try:
                sys.stdout = open(os.devnull, "w")
            except OSError:
                pass

    def failed(error: str, *, rollback_failed: bool = False, archive_invalid: bool = False) -> dict[str, Any]:
        state = read_state(out_dir) or {}
        return {"status": "failed", "error": error, "rollback_failed": rollback_failed,
                "archive_invalid": archive_invalid, "data_changed": bool(state.get("data_changed"))}

    try:
        restored = restore(client or AdbClient(), args.serial, args.user, out_dir / SOURCE_NAME, out_dir, progress,
                           expected_user_serial=args.user_serial, save_snapshot=save_snapshot)
        write_result(out_dir, {"status": "succeeded", "restored": restored})
        return 0
    except RollbackFailed as exc:
        write_result(out_dir, failed(str(exc), rollback_failed=True))
    except ArchiveInvalid as exc:
        write_result(out_dir, failed(str(exc), archive_invalid=True))
    except CaptureFailed as exc:
        write_result(out_dir, failed(str(exc)))
    except AdbError as exc:
        write_result(out_dir, failed(f"The phone stopped answering: {exc}"))
    except Exception as exc:  # noqa: BLE001 — the reason is reported, never swallowed
        write_result(out_dir, failed(f"Unexpected error: {type(exc).__name__}: {exc}"))
    return 1


if __name__ == "__main__":
    sys.exit(run_worker())
