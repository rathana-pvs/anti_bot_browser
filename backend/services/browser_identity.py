"""Which Facebook identity a PC account's browser is logged in as, and which Page it acts as.

Read from two cookies in the browser profile's own cookie store on this machine:
- `c_user`: the logged-in identity's UID;
- `i_user`: set while the identity is switched into a Page (new Pages experience): the Page's ID.

Only these two cookies are read; the session cookies are never read, logged or copied, and nothing
leaves this machine. Chrome on Linux without a keyring encrypts cookie values with a fixed key
("v10"); since cookie database version 24 the plain value starts with a SHA-256 of the cookie's
host. Anything unexpected means no reading rather than a wrong one.

The UID follows the same rules as on phones (Phone Manager): an account is one identity, so the UID
is recorded once; an identity that another active account already is, or a different identity
than the recorded one, puts the account on hold for the person to look at.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.services import android_devices

UID_RE = re.compile(r"[0-9]{5,30}")
COOKIE_PATH = ("chrome_data", "Default", "Cookies")
HOSTS = (".facebook.com", "facebook.com", "www.facebook.com")
_V10_KEY: bytes | None = None


def _key() -> bytes:
    global _V10_KEY
    if _V10_KEY is None:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        _V10_KEY = PBKDF2HMAC(hashes.SHA1(), 16, b"saltysalt", 1).derive(b"peanuts")
    return _V10_KEY


def decrypt(host: str, encrypted: bytes, version: int) -> str | None:
    """A cookie value from Chrome's Linux "v10" encryption; None when it is not that or does not check out."""
    if not isinstance(encrypted, (bytes, bytearray)) or encrypted[:3] != b"v10" or (len(encrypted) - 3) % 16:
        return None
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    decryptor = Cipher(algorithms.AES(_key()), modes.CBC(b" " * 16)).decryptor()
    plain = decryptor.update(bytes(encrypted[3:])) + decryptor.finalize()
    pad = plain[-1] if plain else 0
    if not 1 <= pad <= 16 or plain[-pad:] != bytes([pad]) * pad:
        return None
    plain = plain[:-pad]
    if version >= 24:
        if plain[:32] != hashlib.sha256(host.encode()).digest():
            return None
        plain = plain[32:]
    try:
        return plain.decode("ascii")
    except UnicodeDecodeError:
        return None


def _cookie_file(profile_id: str):
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        return None
    return android_devices.PROFILES_DIR.joinpath(profile_id, *COOKIE_PATH)


def read(profile_id: str) -> dict[str, str | None] | None:
    """{uid, page_id} from the account's browser; None when there is no cookie store or it can't be read.
    uid is None while logged out; page_id is None while acting as the personal profile."""
    path = _cookie_file(profile_id)
    if path is None or not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            version = int((db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone() or [0])[0])
            rows = db.execute(f"SELECT host_key, name, value, encrypted_value FROM cookies WHERE name IN ('c_user', 'i_user') "
                              f"AND host_key IN ({', '.join('?' * len(HOSTS))})", HOSTS).fetchall()
        finally:
            db.close()
    except (sqlite3.Error, ValueError, OSError):
        return None
    found: dict[str, str | None] = {"uid": None, "page_id": None}
    for host, name, value, encrypted in rows:
        try:
            text = value or decrypt(host, encrypted, version)
        except Exception:  # cryptography missing or a broken value: no reading
            return None
        if text and UID_RE.fullmatch(text):
            found["uid" if name == "c_user" else "page_id"] = text
    if found["page_id"] == found["uid"]:
        found["page_id"] = None
    return found


def _pc_config(profile_id: str) -> dict | None:
    import json
    try:
        config = json.loads((android_devices.PROFILES_DIR / profile_id / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(config, dict) or (config.get("runtime") or {}).get("kind") == android_devices.ANDROID_RUNTIME:
        return None
    return config


def refresh(profile_id: str, now: datetime | None = None) -> dict[str, Any] | None:
    """Reads a PC account's browser identity and applies it. Returns what happened:
    {uid, page_id, uid_change: recorded|held_duplicate|held_mismatch|None, page: <Page Manager result>},
    or None when this is not a PC account or its browser could not be read."""
    config = _pc_config(profile_id)
    if config is None:
        return None
    found = read(profile_id)
    if found is None:
        return None
    result: dict[str, Any] = {**found, "uid_change": None, "page": None}
    uid = found["uid"]
    current = (config.get("account") or {}).get("facebook_uid")
    if uid and uid != current:
        if not current:
            owner = android_devices.identity_owner(uid, profile_id)
            if owner:
                if android_devices.hold_account(profile_id, f"Its Facebook identity is already the account {owner['name']}"):
                    result["uid_change"] = "held_duplicate"
            elif android_devices.set_facebook_uid(profile_id, uid):
                result["uid_change"] = "recorded"
        elif android_devices.hold_account(profile_id, "Identity in the browser changed"):
            result["uid_change"] = "held_mismatch"
    if found["page_id"] and result["uid_change"] not in ("held_duplicate", "held_mismatch"):
        from backend.modules.page_manager import pages as page_manager
        result["page"] = page_manager.record_reading(profile_id, {"page_id": found["page_id"]},
                                                     now or datetime.now(timezone.utc))
    return result


def refresh_quietly(profile_id: str, now: datetime | None = None) -> dict[str, Any] | None:
    """Best effort after a visit: never raises into result handling."""
    try:
        result = refresh(profile_id, now)
        if result and result["uid_change"] in ("held_duplicate", "held_mismatch"):
            print(f"[Browser identity] {profile_id} put on hold: {result['uid_change']}")
        return result
    except Exception as error:
        print(f"[Browser identity] Could not read the browser identity of {profile_id}: {error}")
        return None
