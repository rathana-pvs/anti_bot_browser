"""Files a person copies by hand into a PC account's browser container.

Like the phone's gallery copies, this has nothing to do with posting: the file lands in the
browser user's Downloads folder (`/home/chromeuser/Downloads`), which is where Chrome's file
picker opens, so it can be chosen for a profile picture, a document upload and so on. Any kind of
file is accepted.

The folder lives in the container itself, not in the profile's Chrome data, so it is never part
of an account export and the profile directory does not grow. It is emptied when the container is
recreated (the next Start after a Stop). The listing reads the folder as it is, so files the
browser itself downloaded show up too and can be removed here.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from pathlib import Path
from typing import Callable, IO

from backend.config import PROFILES_DIR
from backend.services.android_devices import is_android_profile
from backend.stores import accounts as account_store

MAX_BYTES = 2 * 1024 ** 3
DOWNLOADS = "/home/chromeuser/Downloads"
COPY_TIMEOUT_S = 600.0
EXEC_TIMEOUT_S = 15.0
_PROFILE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_UNSAFE = re.compile(r"[\x00-\x1f\x7f/\\]+")
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class ContainerFileError(RuntimeError):
    """The browser container could not take, list or remove a file."""


class FileNotFound(LookupError):
    pass


# Runs inside the container as chromeuser. argv[1] is the wanted name; the file arrives on stdin.
# It is written under a hidden temporary name and renamed at the end, so the browser never sees a
# half-written file, and an existing file is never overwritten ("photo (1).jpg").
_WRITE = r"""
import json, os, sys
folder = os.path.expanduser("~/Downloads")
os.makedirs(folder, exist_ok=True)
name = sys.argv[1]
stem, ext = os.path.splitext(name)
temp = os.path.join(folder, ".incoming-%d" % os.getpid())
size = 0
with open(temp, "wb") as out:
    while True:
        chunk = sys.stdin.buffer.read(1024 * 1024)
        if not chunk:
            break
        out.write(chunk)
        size += len(chunk)
final, n = name, 0
while os.path.lexists(os.path.join(folder, final)):
    n += 1
    final = "%s (%d)%s" % (stem, n, ext)
os.rename(temp, os.path.join(folder, final))
print(json.dumps({"name": final, "size_bytes": size}))
"""

_LIST = r"""
import datetime, json, os
folder = os.path.expanduser("~/Downloads")
files = []
if os.path.isdir(folder):
    for entry in os.scandir(folder):
        if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
            continue
        info = entry.stat(follow_symlinks=False)
        files.append({"name": entry.name, "size_bytes": info.st_size,
                      "modified_at": datetime.datetime.fromtimestamp(info.st_mtime, datetime.timezone.utc).isoformat()})
print(json.dumps(files))
"""

_REMOVE = r"""
import os, sys
path = os.path.join(os.path.expanduser("~/Downloads"), sys.argv[1])
if not os.path.isfile(path) or os.path.islink(path):
    sys.exit(3)
os.remove(path)
"""

# (command, stdin, timeout) -> (returncode, stdout, stderr)
Runner = Callable[[list[str], "IO[bytes] | None", float], tuple[int, str, str]]


def _run(cmd: list[str], stdin: IO[bytes] | None, timeout: float) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, stdin=stdin if stdin is not None else subprocess.DEVNULL,
                              capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ContainerFileError("The browser took too long to take the file.") from None
    except OSError as exc:
        raise ContainerFileError(f"Docker could not be reached: {exc}") from None
    return proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")


def _container(profile_id: str) -> str:
    if not _PROFILE_ID.fullmatch(profile_id or "") or not account_store.exists(PROFILES_DIR / profile_id):
        raise FileNotFound("Account not found")
    if is_android_profile(profile_id):
        raise ValueError("This account is on a phone. Use Send files to phone instead.")
    return f"isolated_{profile_id}"


def _status(profile_id: str) -> str:
    from backend.services.docker_service import get_container_status
    return get_container_status(profile_id)


def _ensure_running(profile_id: str, status: str) -> None:
    if status == "paused":
        raise ContainerFileError("The browser is paused. Resume it, then send the files.")
    if status != "running":
        raise ContainerFileError("The browser isn't running. Start it, then send the files.")


def _exec(container: str, script: str, *args: str) -> list[str]:
    return ["docker", "exec", "-i", "-u", "chromeuser", container, "python3", "-c", script, *args]


def _lock(profile_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(profile_id, threading.Lock())


def safe_name(original: str) -> str:
    """The file's own name, made safe for the folder: no path, no control characters, not hidden."""
    name = Path((original or "").replace("\\", "/")).name
    name = _UNSAFE.sub("_", name).strip().lstrip(".").strip()
    if not name:
        return "file"
    if len(name.encode("utf-8")) > 200:
        stem, suffix = Path(name).stem, Path(name).suffix[:20]
        while stem and len((stem + suffix).encode("utf-8")) > 200:
            stem = stem[:-1]
        name = (stem or "file") + suffix
    return name


def list_files(profile_id: str, run: Runner = _run) -> dict:
    """What is in the browser's Downloads folder now. A stopped browser has nothing to list."""
    container = _container(profile_id)
    status = _status(profile_id)
    if status != "running":
        return {"files": [], "running": False, "status": status, "folder": DOWNLOADS}
    code, out, err = run(_exec(container, _LIST), None, EXEC_TIMEOUT_S)
    if code != 0:
        raise ContainerFileError(err.strip() or "The browser's files could not be read.")
    try:
        files = json.loads(out)
    except ValueError:
        raise ContainerFileError("The browser's files could not be read.") from None
    files.sort(key=lambda item: item.get("modified_at") or "", reverse=True)
    return {"files": files, "running": True, "status": status, "folder": DOWNLOADS}


def copy_file(profile_id: str, local: Path, original_name: str, run: Runner = _run) -> dict:
    """Copies one file of any kind into the browser's Downloads folder."""
    container = _container(profile_id)
    name = safe_name(original_name)
    size = local.stat().st_size
    if size <= 0:
        raise ValueError(f"{name} is empty.")
    if size > MAX_BYTES:
        raise ValueError(f"{name} is larger than 2 GB.")
    _ensure_running(profile_id, _status(profile_id))
    with _lock(profile_id), local.open("rb") as source:
        code, out, err = run(_exec(container, _WRITE, name), source, max(COPY_TIMEOUT_S, size / (5 * 1024 ** 2)))
    if code != 0:
        if "No space left" in err:
            raise ContainerFileError("This computer's disk is full. Make room, then try again.")
        raise ContainerFileError(err.strip().splitlines()[-1] if err.strip() else f"The browser could not take {name}.")
    try:
        saved = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise ContainerFileError(f"The browser could not take {name}.") from None
    return {"name": saved["name"], "size_bytes": int(saved.get("size_bytes") or size),
            "folder": DOWNLOADS, "original_name": Path(original_name.replace("\\", "/")).name[:200]}


def copy_local_file(profile_id: str, path: str, run: Runner = _run) -> dict:
    """A file dropped onto the app from this computer, by its path (Linux's web view gives only that)."""
    local = Path(path)
    if not local.is_absolute():
        raise ValueError("The dropped file's location could not be read. Click the box to choose it instead.")
    try:
        resolved = local.resolve(strict=True)
    except OSError:
        raise ValueError(f"{local.name} could not be found on this computer.") from None
    if not resolved.is_file():
        raise ValueError(f"{local.name} is not a file.")
    return copy_file(profile_id, resolved, local.name, run)


def remove_file(profile_id: str, name: str, run: Runner = _run) -> dict:
    container = _container(profile_id)
    if not name or name != safe_name(name) or name in (".", ".."):
        raise FileNotFound("File not found")
    _ensure_running(profile_id, _status(profile_id))
    with _lock(profile_id):
        code, _out, err = run(_exec(container, _REMOVE, name), None, EXEC_TIMEOUT_S)
    if code == 3:
        raise FileNotFound("File not found")
    if code != 0:
        raise ContainerFileError(err.strip() or f"{name} could not be removed.")
    return {"removed": name}
