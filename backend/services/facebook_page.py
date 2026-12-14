"""The Page name and follower count that warming visits read from each account's own Page.

Only Facebook Pages are tracked; a personal profile is never updated. On the PC the visit also
copies the profile's address: `profile.php?id=N` gives the Page ID, and `/username` the Page's
username. Each saved reading is passed on to Page Manager, which links the account to its Page.

Account data, kept in its own small file in the account's folder so that
saving it can never overwrite an edit to the account's settings. Only a
completed warming visit writes it. A reading that misses a value keeps the one
saved before: an unreadable follower line never wipes a good number.
"""

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from backend.config import PROFILES_DIR
from backend.services.profile_service import atomic_write_json

FILE_NAME = "facebook_page.json"
MAX_NAME = 80
MAX_FOLLOWERS = 10_000_000_000
# Older than this, the next Auto warming visit starts on the profile to read it again.
REFRESH_AFTER = timedelta(days=3)

ID_RE = re.compile(r"[0-9]{5,30}")
USERNAME_RE = re.compile(r"[A-Za-z0-9.]{3,80}")
# First path parts that are Facebook's own pages, never a Page's username.
NOT_A_USERNAME = {"me", "home.php", "profile.php", "watch", "reel", "reels", "groups", "events", "marketplace",
                  "gaming", "friends", "messages", "notifications", "settings", "login", "login.php",
                  "checkpoint", "photo", "photo.php", "story.php", "permalink.php", "bookmarks", "pages",
                  "people", "search", "hashtag", "help", "privacy", "policies", "business", "ads"}

_lock = threading.Lock()


def address_identity(url) -> dict:
    """{page_id} or {username} from the address of the account's own profile; {} when it shows neither."""
    if not isinstance(url, str) or len(url) > 2000:
        return {}
    parsed = urlparse(url.strip() if "://" in url else f"https://{url.strip()}")
    host = (parsed.hostname or "").casefold()
    if host != "facebook.com" and not host.endswith(".facebook.com"):
        return {}
    parts = [part for part in parsed.path.split("/") if part]
    if parts == ["profile.php"]:
        found = parse_qs(parsed.query).get("id", [])
        return {"page_id": found[0]} if len(found) == 1 and ID_RE.fullmatch(found[0]) else {}
    if len(parts) >= 2 and parts[0].casefold() == "people" and ID_RE.fullmatch(parts[-1]):
        return {"page_id": parts[-1]}
    if len(parts) == 1 and USERNAME_RE.fullmatch(parts[0]) and parts[0].casefold() not in NOT_A_USERNAME:
        if ID_RE.fullmatch(parts[0]):
            return {"page_id": parts[0]}  # facebook.com/<id> opens the profile with that ID
        return {"username": parts[0]}
    return {}


def _path(profile_id: str):
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        return None
    return PROFILES_DIR / profile_id / FILE_NAME


def sanitize(snapshot) -> dict | None:
    """The usable part of a runner's snapshot, or None when nothing in it is usable."""
    if not isinstance(snapshot, dict):
        return None
    clean = {}
    name = snapshot.get("name")
    if (isinstance(name, str) and (name := " ".join(name.split())[:MAX_NAME]) and len(name) >= 2
            and any(char.isalpha() for char in name)):
        clean["name"] = name
    if snapshot.get("kind") != "page":
        return None  # only Pages are tracked; personal profiles are not updated
    clean["kind"] = "page"
    followers = snapshot.get("followers")
    if isinstance(followers, int) and not isinstance(followers, bool) and 0 <= followers < MAX_FOLLOWERS:
        clean["followers"] = followers
    # A Page whose name could not be read (a script shown as boxes) still gets its follower count.
    if "name" not in clean and "followers" not in clean:
        return None
    clean.update(address_identity(snapshot.get("profile_url")))
    page_id = snapshot.get("page_id")
    if not clean.get("page_id") and isinstance(page_id, str) and ID_RE.fullmatch(page_id):
        clean.pop("username", None)
        clean["page_id"] = page_id
    return clean


def load(profile_id: str) -> dict | None:
    path = _path(profile_id)
    if path is None:
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and (value.get("name") or isinstance(value.get("followers"), int)) else None


def record(profile_id: str, snapshot, execution_id: str | None = None, now: datetime | None = None) -> dict | None:
    """Save what a warming visit read; returns the saved data, or None when nothing was saved."""
    clean = sanitize(snapshot)
    path = _path(profile_id)
    if clean is None or path is None or not path.parent.is_dir():
        return None
    now = now or datetime.now(timezone.utc)
    with _lock:
        saved = load(profile_id) or {}
        if "page_id" in clean or "username" in clean:
            # A new address replaces the old one whole: an ID and a username from different visits
            # could belong to different Pages.
            saved.pop("page_id", None)
            saved.pop("username", None)
        value = {**saved, **clean, "seen_at": now.isoformat(), "execution_id": execution_id}
        if "followers" in clean:
            value["followers_seen_at"] = now.isoformat()
        atomic_write_json(path, value)
    try:
        from backend.modules.page_manager import pages as page_manager
        page_manager.record_reading(profile_id, clean, now)
    except Exception as error:  # Page Manager is extra: the reading is saved either way
        print(f"[Facebook page] Page Manager could not use the reading for {profile_id}: {error}")
    return value


def record_from_result(profile_id: str, result, execution_id: str | None = None) -> None:
    """Best effort from a finished warming result: never raises into result handling. On the PC the
    browser's identity (UID and the Page it acts as) is read first, so the reading links to it."""
    from backend.services import browser_identity
    identity = browser_identity.refresh_quietly(profile_id)
    try:
        if isinstance(result, dict) and result.get("account_snapshot") is not None:
            snapshot = result["account_snapshot"]
            if (isinstance(snapshot, dict) and not snapshot.get("profile_url") and identity
                    and identity.get("page_id") and identity.get("uid_change") not in ("held_duplicate", "held_mismatch")):
                # The address could not be copied: the browser's own cookie says which Page it showed.
                snapshot = {**snapshot, "page_id": identity["page_id"]}
            record(profile_id, snapshot, execution_id)
    except Exception as error:
        print(f"[Facebook page] Could not save the page name and followers for {profile_id}: {error}")


def needs_refresh(profile_id: str, now: datetime | None = None) -> bool:
    """No reading yet, or the last one is old: the next visit should start on the profile."""
    saved = load(profile_id)
    if not saved:
        return True
    try:
        seen = datetime.fromisoformat(str(saved.get("seen_at")).replace("Z", "+00:00"))
    except ValueError:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - seen >= REFRESH_AFTER
