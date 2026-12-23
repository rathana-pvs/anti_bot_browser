"""Facebook identities: which Facebook person (UID) is in a backup or on an Android user, and the
account rules that follow from it.

An identity is one Facebook person, known by its numeric UID. It is read from the Facebook app's own
preferences, the same files Hybrid's scan-account reads: `authentication` gives the logged-in UID,
`logged_in_<uid>` its name. Only those named fields are read; session tokens in the same files are
never returned.

The rules, applied whenever a user's identity is learned from the phone (a read, a capture, a
restore's verified write):
- one identity, one active account: an account takes a UID only if no other active (not detached)
  account has it;
- an account is one identity: its `facebook_uid` never changes. If the phone shows another UID on
  its user, the account is put on hold so nothing automatic posts as the wrong person.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import json
import re
import shlex
import tarfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from backend.services import android_devices
from backend.services.adb_client import FACEBOOK_PACKAGE, AdbClient
from backend.stores import accounts as account_store

PACKAGE = FACEBOOK_PACKAGE
MAX_METADATA = 256 * 1024
UID_RE = re.compile(r"[0-9]{5,30}")
AUTH_FILES = (f"app_light_prefs/{PACKAGE}/authentication", "shared_prefs/authentication.xml")

Reader = Callable[[str], bytes]


class IdentityUnreadable(RuntimeError):
    """The files changed while being read, or are larger than identity metadata can be."""


def preference(data: bytes, key: str) -> str | None:
    """One named field from Facebook's preference formats (its binary light prefs, XML shared
    prefs or JSON). None when absent, ambiguous or malformed."""
    if not data or len(data) > MAX_METADATA:
        return None
    if data.startswith(b"\x01\x00\x00\x00"):
        encoded = key.encode("ascii")
        marker = b"\x05" + len(encoded).to_bytes(2, "big") + encoded
        values, offset = set(), 4
        while (offset := data.find(marker, offset)) >= 0:
            start = offset + len(marker)
            if start + 2 > len(data):
                return None
            size = int.from_bytes(data[start:start + 2], "big")
            if start + 2 + size > len(data):
                return None
            try:
                values.add(data[start + 2:start + 2 + size].decode("utf-8"))
            except UnicodeError:
                return None
            offset = start + 2 + size
        return next(iter(values)) if len(values) == 1 else None
    try:
        if data.lstrip().startswith(b"<"):
            root = ET.fromstring(data)
            values = [node.text or node.get("value") for node in root if node.get("name") == key]
            return values[0] if len(values) == 1 else None
        value = json.loads(data).get(key)
        return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else None
    except (ValueError, AttributeError, ET.ParseError):
        return None


def identity_from(read: Reader) -> dict[str, Any]:
    """{uid, name} from the app data `read` returns files of (relative to the app's data folder;
    b"" when missing). uid is None when no logged-in account is found."""
    auth_path, authentication = next(((path, data) for path in AUTH_FILES if (data := read(path))), (None, b""))
    uid = preference(authentication, "uid") or preference(authentication, "user_id")
    if not uid or not UID_RE.fullmatch(uid):
        return {"uid": None, "name": None}
    profile = read(f"app_light_prefs/{PACKAGE}/logged_in_{uid}") or read(f"shared_prefs/logged_in_{uid}.xml")
    profile_uid = preference(profile, "uid")
    if profile_uid and profile_uid != uid:
        raise IdentityUnreadable("Facebook's account files disagree about who is logged in. Try again.")
    name = preference(profile, "name") or preference(profile, "full_name")
    if not name:
        name = " ".join(filter(None, [preference(profile, "first_name"), preference(profile, "last_name")])) or None
    if name and (len(name) > 200 or any(ord(char) < 32 for char in name)):
        name = None
    if auth_path is not None:
        latest = read(auth_path)
        if (preference(latest, "uid") or preference(latest, "user_id")) != uid:
            raise IdentityUnreadable("The Facebook account changed while it was being read. Try again.")
    return {"uid": uid, "name": name}


def archive_has_login(path: Path) -> bool:
    """Whether a backup holds Facebook's login file at all (readable or not). True when the archive
    can't be read, so a caller never takes an unreadable backup for an empty one."""
    names = {f"data/data/{PACKAGE}/{name}" for name in AUTH_FILES}
    try:
        with gzip.open(path, "rb") as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
            return any(member.name in names for member in tar)
    except (OSError, EOFError, tarfile.TarError):
        return True


def identity_in_archive(path: Path) -> dict[str, Any]:
    """The identity a Hybrid-format backup holds, read offline. {uid: None} when it holds none or
    the archive can't be read."""
    prefix = f"data/data/{PACKAGE}/"
    wanted = {*AUTH_FILES}
    files: dict[str, bytes] = {}
    try:
        with gzip.open(path, "rb") as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
            for member in tar:
                name = member.name[len(prefix):] if member.name.startswith(prefix) else None
                if (name is None or not member.isfile() or member.size > MAX_METADATA
                        or not (name in wanted or re.fullmatch(
                            rf"(app_light_prefs/{re.escape(PACKAGE)}/logged_in_\d+|shared_prefs/logged_in_\d+\.xml)", name))):
                    continue
                handle = tar.extractfile(member)
                if handle is not None:
                    files[name] = handle.read()
    except (OSError, EOFError, tarfile.TarError):
        return {"uid": None, "name": None}
    try:
        return identity_from(lambda relative: files.get(relative, b""))
    except IdentityUnreadable:
        return {"uid": None, "name": None}


def phone_reader(client: AdbClient, serial: str, user_id: int) -> Reader:
    """Reads one of the user's Facebook files as root, refusing links and oversized files."""
    root = f"/data/user/{user_id}/{PACKAGE}"

    def read(relative: str) -> bytes:
        path = shlex.quote(f"{root}/{relative}")
        # `adb shell` joins its arguments with spaces, so the script goes as one quoted argument:
        # passed as `sh`, `-c`, script, the phone's shell would run only `sh -c test`.
        script = f"test -f {path} && test ! -L {path} && stat -c %s {path} || true"
        size = client.shell(serial, f"sh -c {shlex.quote(script)}").strip()
        if not size.isdigit():
            return b""
        if int(size) > MAX_METADATA:
            raise IdentityUnreadable("Facebook's account files are larger than expected; nothing was read.")
        try:
            return base64.b64decode("".join(client.shell(serial, "base64", f"{root}/{relative}").split()), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise IdentityUnreadable("Facebook's account files could not be read. Try again.") from exc
    return read


# --- accounts ----------------------------------------------------------------------------------------

def account_uid(profile_id: str) -> str | None:
    config = _config(profile_id)
    value = (config.get("account") or {}).get("facebook_uid") if config else None
    return value if isinstance(value, str) and UID_RE.fullmatch(value) else None


def active_account_with(uid: str, *, except_profile: str | None = None) -> dict | None:
    """The active account that already is this identity, if any. Detached accounts don't count:
    they lost their phone user and are kept only for their history."""
    return android_devices.identity_owner(uid, except_profile)


def _config(profile_id: str) -> dict | None:
    try:
        config = account_store.read(android_devices.PROFILES_DIR / profile_id)
    except (OSError, ValueError):
        return None
    return config if isinstance(config, dict) else None


def _named(profile_id: str, name: str | None, binding: tuple[str, int, int]) -> bool:
    """Gives a stand-in name its Facebook name; the phone takes it the next time the account opens."""
    return android_devices.fill_facebook_name(profile_id, name, binding=binding)


def apply_to_account(phone: str, user_id: int, user_serial: int | None, uid: str | None,
                     name: str | None = None) -> dict[str, Any] | None:
    """Applies what the phone showed on a user to the account linked to it. Returns what changed:
    {profile_id, name, change: recorded|named|held_mismatch|held_duplicate}, or None. `name`, the
    Facebook name, replaces the account's name only while that is a stand-in."""
    from backend.modules.phone_manager import jobs  # imports this module
    link = jobs.linked_account(phone, user_id, user_serial)
    if not link or not uid or user_serial is None:
        return None
    binding = (phone, user_id, user_serial)
    current = account_uid(link["profile_id"])
    if current == uid:
        if _named(link["profile_id"], name, binding):
            return {"profile_id": link["profile_id"], "name": name, "change": "named", "was": link["name"]}
        return None
    if current is None:
        owner = active_account_with(uid, except_profile=link["profile_id"])
        if owner:
            if not android_devices.hold_account(link["profile_id"], f"Its Facebook identity is already the account {owner['name']}",
                                                binding=binding):
                return None
            return {"profile_id": link["profile_id"], "name": link["name"], "change": "held_duplicate", "other": owner}
        if not android_devices.set_facebook_uid(link["profile_id"], uid, binding=binding):
            return None
        named = _named(link["profile_id"], name, binding)
        return {"profile_id": link["profile_id"], "name": name if named else link["name"], "change": "recorded",
                **({"was": link["name"]} if named else {})}
    if not android_devices.hold_account(link["profile_id"], "Identity on the phone changed", binding=binding):
        return None
    return {"profile_id": link["profile_id"], "name": link["name"], "change": "held_mismatch", "found": uid}


def owner_refusal(uid: str | None, *, except_profile: str | None = None) -> str | None:
    """Why an account can't take this identity, or None."""
    owner = uid and active_account_with(uid, except_profile=except_profile)
    if owner:
        return f"This Facebook identity is already the account \"{owner['name']}\". One identity is one account."
    return None


def identity_on_user(phone: str, user_id: int, user_serial: int | None) -> dict[str, Any] | None:
    """{uid, name} the phone last showed on this user, or None (see `uid_on_user`)."""
    from backend.modules.phone_manager import library
    for held in library.current_holders(android_devices.canonical_serial(phone)):
        if user_serial is not None and held["user_id"] == user_id and held["user_serial"] == user_serial:
            return {"uid": held["uid"], "name": held.get("name")} if held["uid"] else None
    return None


def uid_on_user(phone: str, user_id: int, user_serial: int | None) -> str | None:
    """The UID the phone last showed on this user (read, backed up or restored), or None. A user
    with a different serial is a different user, so its observations don't count."""
    from backend.modules.phone_manager import library
    for held in library.current_holders(android_devices.canonical_serial(phone)):
        if user_serial is not None and held["user_id"] == user_id and held["user_serial"] == user_serial:
            return held["uid"]
    return None


# --- attention ---------------------------------------------------------------------------------------
# The Library's system attention is the account's own health (backend/services/account_health.py):
# what warming, queued posting and Check now found. Phone Manager adds no detector of its own.

def _health(profile_id: str, config: dict, history: dict) -> dict:
    from backend.services import account_health
    return account_health.compute(config, account_health.entries_for(history, profile_id))


def _history() -> dict:
    from backend.services import account_health
    return account_health._load_history()


def _succeeded_since(profile_id: str, history: dict, since: float) -> bool:
    from datetime import datetime, timezone

    from backend.services import account_health
    for entry in account_health.entries_for(history, profile_id):
        at = account_health._parse(entry.get("at"))
        if entry.get("status") in account_health.SUCCESS_STATUSES and at and at > datetime.fromtimestamp(since, timezone.utc):
            return True
    return False


def account_attention(remembered: dict[str, float]) -> tuple[dict[str, dict], set[str], dict[str, dict]]:
    """Per UID of an active account: {profile_id, reason} when its health stage is attention. The
    UIDs in `remembered` (uid -> when its last attention was kept) whose new account has run
    successfully since, so the kept reason can be cleared. And per UID of a detached account (one
    that lost its phone user, so its identity is Unused) the attention it was left with."""
    flagged: dict[str, dict] = {}
    passed: set[str] = set()
    detached: dict[str, dict] = {}
    root = android_devices.PROFILES_DIR
    try:
        history = _history()
    except Exception as error:  # health is advice; the Library still lists without it
        print(f"[Phone Manager] Could not read account health: {error}")
        return flagged, passed, detached
    for folder in sorted(root.iterdir()) if root.exists() else []:
        uid = account_uid(folder.name)
        config = _config(folder.name) if uid else None
        if not config:
            continue
        profile_id = config.get("id") or folder.name
        try:
            health = _health(profile_id, config, history)
        except Exception:  # noqa: BLE001 — one unreadable account must not hide the others
            continue
        if android_devices.detached_reason(config.get("runtime")):
            if health.get("stage") == "attention":
                detached.setdefault(uid, {"profile_id": profile_id, "reason": health.get("reason") or "Needs attention"})
            continue
        if health.get("stage") == "attention":
            flagged.setdefault(uid, {"profile_id": profile_id, "reason": health.get("reason") or "Needs attention"})
        elif uid in remembered and _succeeded_since(profile_id, history, remembered[uid]):
            passed.add(uid)
    return flagged, passed, detached


def keep_attention(profile_id: str) -> None:
    """Before an account is removed: if its health is attention, its identity keeps that reason, so
    restoring the identity later warns that this login had a problem when it was last used. Never
    raises: removing the account goes ahead either way."""
    from backend.modules.phone_manager import library
    try:
        uid = account_uid(profile_id)
        config = _config(profile_id) if uid else None
        if not config:
            return
        health = _health(config.get("id") or profile_id, config, _history())
        if health.get("stage") == "attention":
            library.remember_attention(uid, health.get("reason") or "Needs attention")
    except Exception as error:  # noqa: BLE001
        print(f"[Phone Manager] Could not keep the attention reason of {profile_id}: {error}")
