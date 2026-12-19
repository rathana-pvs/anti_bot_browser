"""Update email: add a new email to a phone account's Facebook login and confirm it with the code
Facebook mails to it, read from a Yandex mailbox.

- The mailbox pool (``data/email_mailboxes.json``, readable by this user only): Yandex addresses with
  their app passwords, imported as ``address|app_password`` lines and tested once each. An account is
  given a random working mailbox and keeps it; a mailbox serves any number of accounts.
  Its new email is that mailbox with the account's Facebook UID as a plus tag
  (``name+61593245247095@yandex.com``), so a code is matched to its account by the ``To:`` address.
- The Facebook password: typed only when Facebook asks for it partway through. One saved for the account
  here (``profiles/<id>/facebook_login.json``, readable by this user only) comes first; otherwise Phone
  Manager's backup library's password for the account's Facebook UID. Kept out of ``config.json``, so account lists, exports and
  phone syncs never carry it, and never sent back to the app's screens.
- A record per account (``profiles/<id>/email_update.json``): the email, the status and the last run.
- A run: one queue item per account, a warming item in ``add_email`` mode, so it takes the same account
  and phone locks as any other job. The runner gets a file with the secrets it needs, outside the run's
  evidence folder, removed when the run ends.

The account's old email stays on Facebook. A confirmed new email is saved as the account's email here.
When Facebook first wants a code sent to the account's existing phone or email, the run backs out and the
account is marked ``otp_required``: skipped by design, not failed.
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from backend.config import DATA_DIR, PROFILES_DIR
from backend.services import mailbox_otp
from backend.services.profile_service import atomic_write_json

POOL_FILE = DATA_DIR / "email_mailboxes.json"
LEGACY_FILE = DATA_DIR / "email_mailbox.json"  # the single mailbox saved before the pool
LOGIN_FILE = "facebook_login.json"
RECORD_FILE = "email_update.json"
RUN_FILE_PREFIX = ".email_update_run_"
BATCH_PREFIX = "email_update_"
EXECUTION_PREFIX = "exec_email_"
OPEN_STATUSES = {"pending", "ready", "preparing", "running"}
RUN_OPTIONS = {"add_email": True, "surface": "profile", "max_seconds": 900}
ADDRESS = re.compile(r"[a-z0-9._%-]{1,64}@[a-z0-9.-]+\.[a-z]{2,24}")
MAX_PASSWORD = 200
MAX_IMPORT = 500
TEST_WORKERS = 6
YANDEX = re.compile(r"[a-z0-9._%-]+@(?:yandex\.(?:com|ru|ua|by|kz|com\.tr)|ya\.ru)")
DONE = "confirmed"

_lock = threading.Lock()
_assign_lock = threading.Lock()  # one pick at a time


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_private(path: Path, value: dict) -> None:
    """Like atomic_write_json, but readable and writable by this user only from the first byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def _account_dir(profile_id: str) -> Path:
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        raise ValueError("Unknown account")
    folder = PROFILES_DIR / profile_id
    if not (folder / "config.json").is_file():
        raise ValueError("Account not found")
    return folder


def _config(profile_id: str) -> dict:
    try:
        return json.loads((_account_dir(profile_id) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Account not found") from None


def is_phone_account(config: dict) -> bool:
    from backend.services.android_devices import ANDROID_RUNTIME
    return (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME


# --- the mailbox pool ------------------------------------------------------------------------------

def _yandex(address: str) -> bool:
    return bool(YANDEX.fullmatch(address))


def _legacy() -> list[dict]:
    """The single mailbox saved before the pool existed, as a pool entry."""
    try:
        value = json.loads(LEGACY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    address = str((value or {}).get("address") or "").lower()
    password = str((value or {}).get("app_password") or "")
    if not address or not password:
        return []
    return [{"address": address, "app_password": password, "status": "ok", "error": None,
             "tested_at": None, "added_at": _now()}]


def load_pool() -> list[dict]:
    try:
        value = json.loads(POOL_FILE.read_text(encoding="utf-8"))
        entries = value.get("mailboxes") if isinstance(value, dict) else None
    except (OSError, ValueError):
        entries = None
    if entries is None:
        entries = _legacy()
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("address")]


def _save_pool(entries: list[dict]) -> None:
    _write_private(POOL_FILE, {"mailboxes": entries})


def _base_of(email: str) -> str:
    """name+tag@yandex.com -> name@yandex.com"""
    local, _, domain = str(email or "").lower().partition("@")
    return f"{local.split('+', 1)[0]}@{domain}" if domain else ""


def users() -> dict[str, list[str]]:
    """Which accounts use each mailbox: address -> profile_ids. A mailbox serves any number of accounts,
    each through its own +UID address."""
    taken: dict[str, list[str]] = {}
    if not PROFILES_DIR.is_dir():
        return taken
    for path in PROFILES_DIR.glob(f"*/{RECORD_FILE}"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        address = (record or {}).get("mailbox") or _base_of((record or {}).get("email") or "")
        if address:
            taken.setdefault(address, []).append(path.parent.name)
    return taken


def pool_view() -> dict:
    """The pool without passwords, with how many accounts use each mailbox."""
    taken = users()
    entries = [{"address": entry["address"], "status": entry.get("status") or "untested", "error": entry.get("error"),
                "tested_at": entry.get("tested_at"), "accounts": len(taken.get(entry["address"], []))}
               for entry in load_pool()]
    return {"mailboxes": entries, "working": sum(1 for entry in entries if entry["status"] == "ok")}


def parse_lines(text: str) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """``address|app_password`` per line. Returns the good pairs and, per bad line, why."""
    pairs, errors = [], {}
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        address, sep, password = line.partition("|")
        address, password = address.strip().lower(), "".join(password.split())
        shown = address or line[:40]
        if not sep or not password:
            errors[shown] = "Write each line as address|app_password."
        elif not ADDRESS.fullmatch(address) or "+" in address:
            errors[shown] = "Not a mailbox address (no +tag)."
        elif not _yandex(address):
            errors[shown] = "Only Yandex mailboxes are supported."
        elif len(password) > MAX_PASSWORD:
            errors[shown] = "That app password is too long."
        else:
            pairs.append((address, password))
    return pairs, errors


def _test(address: str, password: str, check=None) -> tuple[str, str | None]:
    check = check or mailbox_otp.check
    try:
        check(address, password, mailbox_otp.DEFAULT_HOST)
        return "ok", None
    except mailbox_otp.MailboxError as error:
        return "failed", str(error)[:300]
    except Exception as error:
        return "failed", f"{type(error).__name__}: {error}"[:300]


def _test_all(pairs: list[tuple[str, str]], check=None) -> dict[str, tuple[str, str | None]]:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=TEST_WORKERS) as pool:
        results = list(pool.map(lambda pair: _test(pair[0], pair[1], check), pairs))
    return {address: result for (address, _), result in zip(pairs, results)}


def import_mailboxes(text: str, check=None) -> dict:
    """Adds each line's mailbox to the pool, or replaces its app password, after one login test each.
    A mailbox whose login fails is kept, marked failed, and never picked."""
    pairs, errors = parse_lines(text)
    pairs = list(dict(pairs).items())  # one entry per address, the last password wins
    if len(pairs) > MAX_IMPORT:
        raise ValueError(f"Import at most {MAX_IMPORT} mailboxes at a time.")
    tested = _test_all(pairs, check)
    added, updated = [], []
    with _lock:
        entries = load_pool()
        by_address = {entry["address"]: entry for entry in entries}
        for address, password in pairs:
            status, error = tested[address]
            entry = {"address": address, "app_password": password, "status": status, "error": error,
                     "tested_at": _now()}
            if address in by_address:
                by_address[address].update(entry)
                updated.append(address)
            else:
                entry["added_at"] = _now()
                entries.append(entry)
                added.append(address)
        _save_pool(entries)
    return {"added": added, "updated": updated, "errors": errors,
            "results": [{"address": address, "status": tested[address][0], "error": tested[address][1]}
                        for address, _ in pairs],
            **pool_view()}


def test_mailboxes(addresses: list[str] | None = None, check=None) -> dict:
    """Tests the login again, for the given addresses or every mailbox."""
    entries = load_pool()
    wanted = [entry for entry in entries if not addresses or entry["address"] in addresses]
    tested = _test_all([(entry["address"], entry["app_password"]) for entry in wanted], check)
    with _lock:
        entries = load_pool()
        for entry in entries:
            if entry["address"] in tested:
                entry["status"], entry["error"] = tested[entry["address"]]
                entry["tested_at"] = _now()
        _save_pool(entries)
    return pool_view()


def remove_mailbox(address: str) -> dict:
    """Takes a mailbox out of the pool. An email already confirmed on Facebook stays there; an account
    that had it but is not confirmed yet gets another mailbox on its next run."""
    address = str(address or "").strip().lower()
    with _lock:
        entries = load_pool()
        kept = [entry for entry in entries if entry["address"] != address]
        if len(kept) == len(entries):
            raise ValueError("No such mailbox.")
        _save_pool(kept)
    return pool_view()


def facebook_uid(profile_id: str) -> str:
    """The account's Facebook UID (numeric), as the phone recorded it; '' when not known yet."""
    try:
        uid = str((_config(profile_id).get("account") or {}).get("facebook_uid") or "").strip()
    except ValueError:
        return ""
    return uid if uid.isdigit() else ""


def email_for(address: str, profile_id: str) -> str:
    """The mailbox with the account's Facebook UID as its plus tag: name+61593245247095@yandex.com."""
    uid = facebook_uid(profile_id)
    return mailbox_otp.plus_address(address, uid) if address and uid else ""


def mailbox_of(profile_id: str) -> dict | None:
    """The pool entry this account was given, or None."""
    record = load_record(profile_id)
    address = record.get("mailbox") or _base_of(record.get("email") or "")
    return next((entry for entry in load_pool() if entry["address"] == address), None) if address else None


def assign(profile_id: str, rng: random.Random | None = None) -> dict:
    """This account's mailbox: the one it already has, else a random working one. Mailboxes are shared:
    each account gets its own +UID address in it. The choice is kept, so retries and finishing a
    confirmation read the same inbox."""
    rng = rng or random.Random()
    with _assign_lock:
        record = load_record(profile_id)
        current = mailbox_of(profile_id)
        if current is not None:
            if current.get("status") == "failed":
                raise ValueError(f"Its mailbox {current['address']} cannot log in; test it again or replace its app password.")
            address = current["address"]
        elif record.get("status") == DONE:
            raise ValueError("This account already has its new email confirmed.")
        else:
            working = [entry["address"] for entry in load_pool() if entry.get("status") == "ok"]
            if not working:
                raise ValueError("No working Yandex mailbox: add one in Settings › Mailboxes.")
            address = rng.choice(working)
        record.update(mailbox=address, email=email_for(address, profile_id))
        _save_record(profile_id, record)
        return next(entry for entry in load_pool() if entry["address"] == address)


# --- Facebook passwords ----------------------------------------------------------------------------

def _load_login(profile_id: str) -> dict:
    try:
        value = json.loads((_account_dir(profile_id) / LOGIN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _backup_password(profile_id: str) -> str:
    """The password Phone Manager's backup library holds for the account's Facebook UID, or ''."""
    uid = facebook_uid(profile_id)
    if not uid:
        return ""
    try:
        from backend.modules.phone_manager import library
        return str((library.credentials(uid) or {}).get("password") or "")
    except Exception:
        return ""


def facebook_password(profile_id: str) -> tuple[str, str | None]:
    """(password, where from): one saved for this account here first, else the backup library's."""
    own = str(_load_login(profile_id).get("password") or "")
    if own:
        return own, "account"
    backup = _backup_password(profile_id)
    return (backup, "backup") if backup else ("", None)


def has_password(profile_id: str) -> bool:
    return bool(facebook_password(profile_id)[0])


def set_password(profile_id: str, password: str) -> bool:
    """Saves the account's Facebook password; an empty one removes it. Returns whether one is saved."""
    folder = _account_dir(profile_id)
    password = str(password or "")
    if len(password) > MAX_PASSWORD:
        raise ValueError("That password is too long.")
    path = folder / LOGIN_FILE
    with _lock:
        if not password:
            path.unlink(missing_ok=True)
            return False
        _write_private(path, {"password": password, "saved_at": _now()})
    return True


# --- records ---------------------------------------------------------------------------------------

def load_record(profile_id: str) -> dict:
    try:
        value = json.loads((_account_dir(profile_id) / RECORD_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _save_record(profile_id: str, record: dict) -> None:
    with _lock:
        atomic_write_json(_account_dir(profile_id) / RECORD_FILE, record)


def view(profile_id: str) -> dict:
    try:
        config = _config(profile_id)
    except ValueError as error:
        return {"profile_id": profile_id, "error": str(error), "status": "none"}
    record = load_record(profile_id)
    return {
        "profile_id": profile_id,
        "name": config.get("name") or profile_id,
        "phone": is_phone_account(config),
        "has_password": has_password(profile_id),
        "password_source": facebook_password(profile_id)[1],
        "current_email": (config.get("account") or {}).get("email") or "",
        "facebook_uid": facebook_uid(profile_id),
        "mailbox": record.get("mailbox") or _base_of(record.get("email") or ""),
        "new_email": record.get("email") or "",
        "status": record.get("status") or "none",
        "execution_id": record.get("execution_id"),
        "last_run": record.get("last_run"),
    }


# --- runs ------------------------------------------------------------------------------------------

def is_email_update_batch(batch: dict) -> bool:
    return str(batch.get("batch_id", "")).startswith(BATCH_PREFIX)


def ready_reason(profile_id: str) -> str | None:
    """Why this account cannot be queued now, or None. The mailbox is picked when it is queued."""
    from backend.services import account_hold
    try:
        config = _config(profile_id)
    except ValueError as error:
        return str(error)
    if not is_phone_account(config):
        return "Update email runs on phone accounts only for now."
    if account_hold.on_hold(config):
        return "The account is on hold; release it first."
    if not facebook_uid(profile_id):
        return "This account's Facebook UID is not known yet; open the account on its phone once first."
    if load_record(profile_id).get("status") == DONE:
        return "This account already has its new email confirmed."
    return None


def open_run(queue: dict, profile_id: str) -> dict | None:
    for batch in queue.get("daily_batches") or []:
        if not is_email_update_batch(batch):
            continue
        for post in batch.get("posts") or []:
            for execution in post.get("executions") or []:
                if execution.get("profile_id") == profile_id and execution.get("status") in OPEN_STATUSES:
                    return execution
    return None


def add_run(queue: dict, profile_id: str, now: datetime) -> dict:
    """One Update email item for this account in today's batch, which starts right away."""
    day = now.astimezone().date().isoformat()
    batch_id = f"{BATCH_PREFIX}{day}"
    batches = queue.setdefault("daily_batches", [])
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        batch = {
            "batch_id": batch_id, "name": f"Update email · {day}", "created_at": now.isoformat(),
            "target_profiles": [], "profile_execution_order": [], "posting_order_per_profile": {},
            "schedule_window": {"start_now": True, "profile_stagger_seconds": 0, "batch_iteration_delay_seconds": 0,
                                "session_preparation_mode": "off", "execution_flow": "resource_bounded"},
            "posts": [],
        }
        batches.append(batch)
    if profile_id not in batch["target_profiles"]:
        batch["target_profiles"].append(profile_id)
        batch["profile_execution_order"].append(profile_id)
    index = len(batch["posts"])
    stamp = now.isoformat()
    execution = {
        "execution_id": f"{EXECUTION_PREFIX}{int(now.timestamp() * 1000)}_{index}",
        "profile_id": profile_id, "scheduled_at": stamp, "batch_iteration_index": index,
        "spun_caption": "", "status": "pending", "stage": "pending",
        "stage_history": [{"stage": "pending", "timestamp": stamp, "reason": "email_update_requested"}],
        "preparation_mode": "off", "preparation_status": "not_requested",
        "retry_count": 0, "error": None, "published_at": None, "logs": [],
        "add_email": True,
    }
    batch["posts"].append({
        "post_id": f"email_update_{index + 1}", "type": "warming", "media_file": "", "base_caption": "",
        "first_comment": None, "scrolls": 1, "warming_options": dict(RUN_OPTIONS),
        "ai_spin": False, "executions": [execution],
    })
    return execution


def mark_queued(profile_id: str, execution_id: str) -> None:
    record = load_record(profile_id)
    record.update(status="queued", execution_id=execution_id, queued_at=_now())
    _save_record(profile_id, record)


def runner_file(profile_id: str, execution_id: str) -> Path:
    """What the runner needs, secrets included, in a file of its own beside the account's config: not
    in the evidence folder. remove_runner_file deletes it when the run ends."""
    if not facebook_uid(profile_id):
        raise ValueError("This account's Facebook UID is not known yet.")
    mailbox = assign(profile_id)
    folder = _account_dir(profile_id)
    for left in folder.glob(f"{RUN_FILE_PREFIX}*.json"):  # from a run the backend never saw end
        left.unlink(missing_ok=True)
    value = {
        "email": email_for(mailbox["address"], profile_id),
        "facebook_password": facebook_password(profile_id)[0],
        "mailbox": {"address": mailbox["address"], "app_password": mailbox["app_password"],
                    "host": mailbox_otp.DEFAULT_HOST},
    }
    path = folder / f"{RUN_FILE_PREFIX}{re.sub(r'[^A-Za-z0-9_]', '', execution_id)}.json"
    _write_private(path, value)
    return path


def remove_runner_file(profile_id: str, execution_id: str) -> None:
    try:
        folder = _account_dir(profile_id)
    except ValueError:
        return
    (folder / f"{RUN_FILE_PREFIX}{re.sub(r'[^A-Za-z0-9_]', '', execution_id)}.json").unlink(missing_ok=True)


def _save_account_email(profile_id: str, address: str) -> str:
    """The confirmed email as the account's email here; returns the one it replaces."""
    from backend.services import android_network
    from backend.services.profile_service import utc_now
    path = _account_dir(profile_id) / "config.json"
    with android_network._write_lock:  # the lock phone code saves account configs with
        config = json.loads(path.read_text(encoding="utf-8"))
        account = config.setdefault("account", {})
        previous = account.get("email") or ""
        account["email"] = address
        config["updated_at"] = utc_now()
        atomic_write_json(path, config)
    return previous


def _save_identity_email(profile_id: str, address: str) -> None:
    """The confirmed email on the account's identity in Phone Manager's library, beside its password."""
    uid = facebook_uid(profile_id)
    if not uid or not address:
        return
    try:
        from backend.modules.phone_manager import library
        library.set_email(uid, address, _config(profile_id).get("name"))
    except Exception as failure:
        print(f"[Update email] Could not save the email on identity {uid}: {failure}")


def record_result(profile_id: str, execution_id: str, status: str, result: dict | None, error: str | None = None) -> None:
    """The run's outcome kept with the account. Never raises into result handling."""
    remove_runner_file(profile_id, execution_id)
    try:
        record = load_record(profile_id)
        outcome = (result or {}).get("email")
        if status == "completed" and outcome in ("confirmed", "already_added"):
            record["status"] = DONE
            confirmed = record.get("email") or (result or {}).get("address") or ""
            previous = _save_account_email(profile_id, confirmed)
            if previous and previous != confirmed:
                record["previous_email"] = previous
            _save_identity_email(profile_id, confirmed)
        elif status == "completed" and outcome == "would_add":
            record["status"] = "rehearsed"
        elif outcome == "needs_existing_otp":
            # By design, not a failure: Facebook wants a code from the account's existing phone or email.
            record["status"] = "otp_required"
        elif outcome == "needs_password":
            record["status"] = "needs_password"
        else:
            record["status"] = "failed"
        record["last_run"] = {"at": _now(), "execution_id": execution_id, "outcome": outcome,
                              "stage": (result or {}).get("stage"),
                              "error": error or (result or {}).get("reason")}
        _save_record(profile_id, record)
    except Exception as failure:
        print(f"[Update email] Could not save the run result for {profile_id}: {failure}")
