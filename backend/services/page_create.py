"""Create Page on phone: a phone account makes a new Facebook Page and is switched into it.

Started from Page Manager with the account, the Page name and a category.

- A run: one queue item for the account, a warming item in ``create_page`` mode, so it takes the same
  account and phone locks (and waits out a rooted phone) like any other job. The runner gets a small file
  with the name and category beside the account's config, removed when the run ends.
- A record per account (``profiles/<id>/page_create.json``): the name, category, status and last run.
- When the Page is made, Page Manager gets it (without its Facebook ID: the account's next warming visit
  reads that and links it), the account works as it, and the account's UID is its admin.

Creating a Page is not idempotent: a run that tapped Create but could not see the Page ends
``uncertain``, and so does a run that ended without any result (the app closed mid-run). Neither is ever
retried by itself; another run for that account needs the person to confirm they checked the phone.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from backend.config import PROFILES_DIR
from backend.services.profile_service import atomic_write_json
from backend.stores import accounts as account_store

RECORD_FILE = "page_create.json"
RUN_FILE_PREFIX = ".page_create_run_"
BATCH_PREFIX = "page_create_"
EXECUTION_PREFIX = "exec_page_create_"
OPEN_STATUSES = {"pending", "ready", "preparing", "running"}
RUN_OPTIONS = {"create_page": True, "surface": "profile", "max_seconds": 900}
MAX_NAME = 75
MAX_CATEGORY = 80
# Statuses that need the person to look at the phone before another run.
UNSURE = {"uncertain", "unknown"}

_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _account_dir(profile_id: str) -> Path:
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        raise ValueError("Unknown account")
    folder = PROFILES_DIR / profile_id
    if not account_store.exists(folder):
        raise ValueError("Account not found")
    return folder


def _config(profile_id: str) -> dict:
    try:
        return account_store.read(_account_dir(profile_id))
    except (OSError, ValueError):
        raise ValueError("Account not found") from None


def is_phone_account(config: dict) -> bool:
    from backend.services.android_devices import ANDROID_RUNTIME
    return (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME


def clean_values(name: str, category: str) -> tuple[str, str]:
    """The Page name and category as they will be typed: single spaces, within Facebook's lengths."""
    name = " ".join(str(name or "").split())
    category = " ".join(str(category or "").split())
    if not name:
        raise ValueError("Enter the Page name.")
    if len(name) > MAX_NAME:
        raise ValueError(f"A Page name has at most {MAX_NAME} characters.")
    if not re.search(r"[^\W_]", name):
        raise ValueError("The Page name needs letters or digits.")
    if not category:
        raise ValueError("Enter a category.")
    if len(category) > MAX_CATEGORY:
        raise ValueError(f"A category has at most {MAX_CATEGORY} characters.")
    return name, category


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


def status_of(record: dict, queue: dict | None, profile_id: str) -> str:
    """The record's status, with a queued run that is no longer in the queue and never reported back
    shown as ``unknown``: it may have tapped Create."""
    status = record.get("status") or "none"
    if status in ("queued", "running") and queue is not None and open_run(queue, profile_id) is None:
        return "unknown"
    return status


def view(profile_id: str, queue: dict | None = None) -> dict:
    try:
        config = _config(profile_id)
    except ValueError as error:
        return {"profile_id": profile_id, "error": str(error), "status": "none"}
    record = load_record(profile_id)
    return {
        "profile_id": profile_id,
        "account_name": config.get("name") or profile_id,
        "phone": is_phone_account(config),
        "name": record.get("name") or "",
        "category": record.get("category") or "",
        "status": status_of(record, queue, profile_id),
        "rehearse": bool(record.get("rehearse")),
        "page_id": record.get("page_id"),
        "switched": record.get("switched"),
        "execution_id": record.get("execution_id"),
        "last_run": record.get("last_run"),
    }


# --- runs ------------------------------------------------------------------------------------------

def is_page_create_batch(batch: dict) -> bool:
    return str(batch.get("batch_id", "")).startswith(BATCH_PREFIX)


def ready_reason(profile_id: str, queue: dict, confirm_retry: bool = False) -> str | None:
    """Why this account cannot be queued now, or None."""
    from backend.services import account_hold, android_devices
    try:
        config = _config(profile_id)
    except ValueError as error:
        return str(error)
    if not is_phone_account(config):
        return "Create Page runs on phone accounts only."
    if android_devices.detached_reason(config.get("runtime")):
        return "This account lost its phone user."
    if account_hold.on_hold(config):
        return "The account is on hold; release it first."
    working = (config.get("account") or {}).get("page_id")
    if isinstance(working, str) and working:
        return "This account already works as a Page; create the new Page from an account that does not."
    if open_run(queue, profile_id):
        return "This account already has a Create Page run waiting."
    status = status_of(load_record(profile_id), queue, profile_id)
    if status in UNSURE and not confirm_retry:
        return ("The last run may have created a Page already. Check the phone, then confirm that no Page "
                "was made to try again.")
    return None


def open_run(queue: dict, profile_id: str) -> dict | None:
    for batch in queue.get("daily_batches") or []:
        if not is_page_create_batch(batch):
            continue
        for post in batch.get("posts") or []:
            for execution in post.get("executions") or []:
                if execution.get("profile_id") == profile_id and execution.get("status") in OPEN_STATUSES:
                    return execution
    return None


def add_run(queue: dict, profile_id: str, now: datetime) -> dict:
    """One Create Page item for this account in today's batch, which starts right away."""
    day = now.astimezone().date().isoformat()
    batch_id = f"{BATCH_PREFIX}{day}"
    batches = queue.setdefault("daily_batches", [])
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        batch = {
            "batch_id": batch_id, "name": f"Create Page · {day}", "created_at": now.isoformat(),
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
        "stage_history": [{"stage": "pending", "timestamp": stamp, "reason": "page_create_requested"}],
        "preparation_mode": "off", "preparation_status": "not_requested",
        "retry_count": 0, "error": None, "published_at": None, "logs": [],
        "create_page": True,
    }
    batch["posts"].append({
        "post_id": f"page_create_{index + 1}", "type": "warming", "media_file": "", "base_caption": "",
        "first_comment": None, "scrolls": 1, "warming_options": dict(RUN_OPTIONS),
        "ai_spin": False, "executions": [execution],
    })
    return execution


def mark_queued(profile_id: str, execution_id: str, name: str, category: str, rehearse: bool = False) -> None:
    """`rehearse`: the run goes through every screen up to Create, then out again, making nothing."""
    record = load_record(profile_id)
    record.update(status="queued", execution_id=execution_id, queued_at=_now(), name=name, category=category,
                  page_id=None, switched=None, rehearse=bool(rehearse))
    _save_record(profile_id, record)


def _run_file(folder: Path, execution_id: str) -> Path:
    return folder / f"{RUN_FILE_PREFIX}{re.sub(r'[^A-Za-z0-9_]', '', execution_id)}.json"


def runner_file(profile_id: str, execution_id: str) -> Path:
    """The name and category for the runner, beside the account's config (never in the evidence folder).
    remove_runner_file deletes it when the run ends."""
    record = load_record(profile_id)
    name, category = clean_values(record.get("name") or "", record.get("category") or "")
    folder = _account_dir(profile_id)
    for left in folder.glob(f"{RUN_FILE_PREFIX}*.json"):  # from a run the backend never saw end
        left.unlink(missing_ok=True)
    path = _run_file(folder, execution_id)
    atomic_write_json(path, {"name": name, "category": category, "dry_run": bool(record.get("rehearse"))})
    record["status"] = "running"
    _save_record(profile_id, record)
    return path


def remove_runner_file(profile_id: str, execution_id: str) -> None:
    try:
        folder = _account_dir(profile_id)
    except ValueError:
        return
    _run_file(folder, execution_id).unlink(missing_ok=True)


def _add_to_page_manager(profile_id: str, name: str, category: str, working: bool) -> str | None:
    """The new Page in Page Manager with the account's UID as its admin, and, when the account was switched
    into it, worked as by the account. Its Facebook ID is not known yet: the account's next warming visit
    reads it and links the Page."""
    from backend.modules.page_manager import library, pages
    try:
        page = library.create_page("", name, category=category or None, notes="Created on the phone by this app.")
        if working:
            pages.set_working_page(profile_id, page["page_id"])
        else:
            uid = str((_config(profile_id).get("account") or {}).get("facebook_uid") or "")
            if library.ID_RE.fullmatch(uid):
                library.add_admin(page["page_id"], uid, source=library.ACCOUNT)
        return page["page_id"]
    except Exception as failure:
        print(f"[Create Page] Could not add {name!r} to Page Manager for {profile_id}: {failure}")
        return None


def _is_requested_page(profile_id: str, record: dict, using: str | None) -> bool:
    """Whether the Page the account was found working as is the one this run was asked to make: the same
    name, or its last words when the switcher showed the name cut short ("Dispatch" for "Canyon Edge
    Dispatch"), and then only for an account with no Page in Page Manager yet, so it had no other."""
    from backend.modules.page_manager.pages import same_name
    wanted, seen = " ".join(str(record.get("name") or "").split()), " ".join(str(using or "").split())
    if not wanted or not seen:
        return False
    if same_name(wanted, seen):
        return True
    try:
        if (_config(profile_id).get("account") or {}).get("page_id"):
            return False
    except ValueError:
        return False
    return wanted.casefold().split()[-len(seen.split()):] == seen.casefold().split()


def record_result(profile_id: str, execution_id: str, status: str, result: dict | None, error: str | None = None,
                  runner_started: bool = False) -> None:
    """The run's outcome kept with the account. Never raises into result handling."""
    remove_runner_file(profile_id, execution_id)
    try:
        record = load_record(profile_id)
        outcome = (result or {}).get("page")
        tapped = bool((result or {}).get("create_tapped"))
        if status == "completed" and outcome == "created":
            record["status"] = "created"
            record["switched"] = bool((result or {}).get("switched"))
            record["page_id"] = _add_to_page_manager(profile_id, record.get("name") or (result or {}).get("name") or "",
                                                     record.get("category") or "", record["switched"])
        elif outcome == "already_page" and _is_requested_page(profile_id, record, (result or {}).get("using_page")):
            # The account already works as the Page this run was for (Diana Helen, December 2026: a first try
            # stopped at the name step, the Page was made anyway, and the retry found the account using it).
            record["status"] = "created"
            record["switched"] = True
            record["page_id"] = _add_to_page_manager(profile_id, record.get("name") or "", record.get("category") or "",
                                                     True)
        elif status == "completed" and outcome == "would_create":
            record["status"] = "rehearsed"
        elif outcome == "denied":
            # Facebook said the account cannot create a Page: Create was tapped, but nothing was made.
            record["status"] = "failed"
        elif record.get("rehearse") and not tapped:
            record["status"] = "failed"  # a rehearsal never taps Create
        elif tapped or outcome == "uncertain" or (result is None and runner_started):
            # Create may have gone through: the person checks the phone before another run.
            record["status"] = "uncertain"
        else:
            record["status"] = "failed"
        record["last_run"] = {"at": _now(), "execution_id": execution_id, "outcome": outcome or status,
                              "stage": (result or {}).get("stage"),
                              "error": error or (result or {}).get("reason")}
        _save_record(profile_id, record)
    except Exception as failure:
        print(f"[Create Page] Could not save the run result for {profile_id}: {failure}")


# --- Page names from Gemini ------------------------------------------------------------------------

NAME_STYLES = {
    "letters": ("Letters only: an abbreviation of 2 to 4 capital letters, such as NTN or SBL. Nothing else in the "
                "name."),
    "letters_word": ("Letters and a word: an abbreviation of 2 to 4 capital letters followed by one word about the "
                     "topic, such as NTN News or SBL Daily."),
    "words": "Words: a short name of 2 to 4 ordinary words, such as Daily Lens News or Harbor Street Report.",
}
MAX_SUGGESTIONS = 50
# Abbreviations of well-known news outlets and broadcasters: a Page using one would pass for them.
FAMOUS_LETTERS = {
    "ABC", "AP", "AFP", "BBC", "CBC", "CBS", "CNA", "CNBC", "CNN", "CTV", "DW", "ESPN", "FOX", "HBO", "ITV", "MSNBC",
    "NBC", "NHK", "NPR", "NYT", "PBS", "RT", "SBS", "SKY", "TMZ", "UPI", "VOA", "WSJ", "WAPO", "RFA", "RFI", "VOX",
    "CGTN", "KBS", "MBC", "TVB", "TBS", "ANN", "AJ", "NDTV", "ARY", "GMA", "BNN", "WION",
}
NAME_SYSTEM = """You invent names for new Facebook Pages that share {topic}.
Style: {style}
Every name must be new and made up. Never use or imitate the name or abbreviation of a real, existing news
organisation, broadcaster, newspaper, brand or public figure, and never a name in "avoid".
No emoji, no hashtags, no quotes, no web addresses, no words like official or verified. Each name is different
from the others. At most {max_len} characters."""


def _name_schema():
    from pydantic import BaseModel, ConfigDict, Field

    class PageNames(BaseModel):
        model_config = ConfigDict(extra="ignore")
        names: list[str] = Field(description="The Page names, one per entry.")
    return PageNames


def usable_name(name: str, style: str, taken: set[str]) -> str | None:
    """The name cleaned, or None when it breaks the style, repeats a taken one, or borrows a famous outlet's letters."""
    from backend.modules.page_manager.pages import same_name
    import unicodedata
    text = re.sub(r"[\"“”#@]|https?://\S+", "", str(name or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "S" or ch in "&+")  # no emoji or symbols
    text = " ".join(text.split()).strip(" .,-")
    if not text or len(text) > MAX_NAME or not re.search(r"[^\W_]", text):
        return None
    words = text.split()
    letters = words[0].replace(".", "").upper() if words else ""
    if style == "letters":
        if len(words) != 1 or not re.fullmatch(r"[A-Z]{2,4}", words[0].replace(".", "")):
            return None
        text = letters
    elif style == "letters_word":
        if len(words) < 2 or not re.fullmatch(r"[A-Z]{2,4}", words[0].replace(".", "")):
            return None
        text = " ".join([letters, *words[1:]])
    elif len(words) < 2:
        return None
    if any(word.replace(".", "").upper() in FAMOUS_LETTERS for word in words):
        return None
    if any(squashed == re.sub(r"[^a-z0-9]", "", text.casefold()) for squashed in taken) \
            or any(len(other) > 4 and same_name(text, other) for other in taken):
        return None
    return text


def suggest_names(ai_config, count: int, style: str, topic: str, avoid: list[str] | None = None,
                  generate=None) -> list[str]:
    """`count` new Page names from Gemini in the given style, none already in Page Manager or in `avoid`.
    Asks again (at most twice more) when too many answers were not usable."""
    if style not in NAME_STYLES:
        raise ValueError("Unknown name style.")
    count = max(1, min(int(count), MAX_SUGGESTIONS))
    topic = " ".join(str(topic or "").split())[:80] or "news"
    if generate is None:
        from backend.services.ai.generate import generate_json
        generate = generate_json
    try:
        from backend.modules.page_manager import library
        existing = [page["name"] for page in library.pages()]
    except Exception:
        existing = []
    taken_names = [*existing, *(avoid or [])]
    taken = {re.sub(r"[^a-z0-9]", "", name.casefold()) for name in taken_names if name}
    taken |= {name for name in taken_names if len(name) > 4}  # kept whole for the close-match check
    names: list[str] = []
    for _ in range(3):
        wanted = count - len(names)
        if wanted <= 0:
            break
        answer = generate(ai_config, system=NAME_SYSTEM.format(topic=topic, style=NAME_STYLES[style], max_len=MAX_NAME),
                          schema=_name_schema(), action="page_names",
                          context={"how_many": wanted + 3, "topic": topic, "avoid": (taken_names + names)[-200:]})
        raw = answer.get("names") if isinstance(answer, dict) else getattr(answer, "names", [])
        for item in raw or []:
            name = usable_name(item, style, taken)
            if name and len(names) < count:
                names.append(name)
                taken.add(re.sub(r"[^a-z0-9]", "", name.casefold()))
                if len(name) > 4:
                    taken.add(name)
    if not names:
        raise ValueError("Gemini's names were not usable; try again.")
    return names
