"""Fill Page info: a bio, website, email, phone, address and photos for the Facebook Pages of phone and PC accounts.

Three parts, each kept on this computer:

- The kit (``data/page_info_kit.json``): what the user entered once and reuses every time — their own
  website list, the profile and cover photo folders, the news topic and which fields to fill.
- A plan per account (``profiles/<id>/page_info.json``): the values to fill, made from the kit, the
  account proxy's exit location and one Gemini answer. The user can read and edit it before a run.
- A run: one queue item per account, a warming item in ``page_info`` mode, so it takes the same account
  and phone locks as any other job. The phone runner fills only fields that are still empty; nothing
  already on the Page is replaced. Its result is written back into the plan file.

Photos are picked at random from the folders, and a photo given to one account is not given to another
while unused ones remain (``data/page_info_photos.json``).

A US Page's phone is its city's real area code with a number from 555-0100 to 555-0199, the range kept
for fiction and never given to a real line, so no real person's number ends up on a Page. Elsewhere
there is no such range, and no phone is planned.
"""

from __future__ import annotations

import json
import random
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from backend.config import DATA_DIR, PROFILES_DIR
from backend.services.profile_service import atomic_write_json
from backend.stores import accounts as account_store

KIT_FILE = DATA_DIR / "page_info_kit.json"
PHOTOS_FILE = DATA_DIR / "page_info_photos.json"
PLAN_FILE = "page_info.json"

FIELDS = ("bio", "website", "email", "phone", "address", "profile_photo", "cover_photo")
TOPICS = {
    "usa": "news about the United States",
    "world": "news from around the world",
    "usa_world": "news about the United States and around the world",
}
PHOTO_TYPES = (".jpg", ".jpeg", ".png")  # what the phone's gallery writer takes
MAX_WEBSITES = 200
MAX_BIO = 200  # Facebook allows 255; shorter reads better
BATCH_PREFIX = "page_info_"
EXECUTION_PREFIX = "exec_pageinfo_"
OPEN_STATUSES = {"pending", "ready", "preparing", "running"}
RUN_OPTIONS = {"page_info": True, "surface": "profile", "max_seconds": 900}

DEFAULT_KIT = {
    "websites": [],
    "profile_folder": "",
    "cover_folder": "",
    "topic": "usa_world",
    "fields": {field: True for field in FIELDS},
    # Off: fill only what is empty on the Page. On: replace every chosen field with the plan's value.
    "overwrite": False,
}

_lock = threading.Lock()


# --- the kit ---------------------------------------------------------------------------------------

def _domain(value: str) -> str:
    """'https://www.AsianDot.com/news' -> 'asiandot.com'; '' when it is not a web address."""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    try:
        host = (urlsplit(text).hostname or "").lower()
    except ValueError:
        return ""
    host = host[4:] if host.startswith("www.") else host
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}", host):
        return ""
    return host


def clean_kit(value: dict) -> dict:
    """The kit as saved: websites as plain domains without repeats, folders as given, known fields only."""
    if not isinstance(value, dict):
        raise ValueError("The Page info settings must be an object.")
    websites, seen, bad = [], set(), []
    raw = value.get("websites") or []
    if isinstance(raw, str):
        raw = re.split(r"[\s,]+", raw)
    for item in raw:
        if not str(item).strip():
            continue
        domain = _domain(item)
        if not domain:
            bad.append(str(item).strip()[:60])
        elif domain not in seen:
            seen.add(domain)
            websites.append(domain)
    if bad:
        raise ValueError(f"Not a website: {', '.join(bad[:3])}")
    if len(websites) > MAX_WEBSITES:
        raise ValueError(f"Enter at most {MAX_WEBSITES} websites.")
    topic = value.get("topic") or DEFAULT_KIT["topic"]
    if topic not in TOPICS:
        raise ValueError("Choose USA news, world news, or both.")
    fields_in = value.get("fields") or {}
    if not isinstance(fields_in, dict):
        raise ValueError("fields must be an object")
    fields = {field: bool(fields_in.get(field, True)) for field in FIELDS}
    folders = {}
    for key in ("profile_folder", "cover_folder"):
        folder = str(value.get(key) or "").strip()
        if folder and not Path(folder).expanduser().is_dir():
            raise ValueError(f"Folder not found: {folder}")
        folders[key] = str(Path(folder).expanduser()) if folder else ""
    return {"websites": websites, **folders, "topic": topic, "fields": fields,
            "overwrite": value.get("overwrite") is True}


def load_kit() -> dict:
    try:
        saved = json.loads(KIT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULT_KIT))
    kit = {**json.loads(json.dumps(DEFAULT_KIT)), **(saved if isinstance(saved, dict) else {})}
    kit["fields"] = {field: bool((kit.get("fields") or {}).get(field, True)) for field in FIELDS}
    kit["overwrite"] = kit.get("overwrite") is True
    return kit


def save_kit(value: dict) -> dict:
    kit = clean_kit(value)
    with _lock:
        atomic_write_json(KIT_FILE, kit)
    return kit_view(kit)


def folder_photos(folder: str) -> list[str]:
    if not folder:
        return []
    try:
        return sorted(str(path) for path in Path(folder).iterdir()
                      if path.is_file() and path.suffix.lower() in PHOTO_TYPES and not path.name.startswith("."))
    except OSError:
        return []


def kit_view(kit: dict | None = None) -> dict:
    """The kit with how many usable photos each folder holds and how many are still unused."""
    kit = kit or load_kit()
    used = _load_photos_used()
    view = dict(kit)
    for kind in ("profile", "cover"):
        photos = folder_photos(kit.get(f"{kind}_folder", ""))
        view[f"{kind}_photos"] = {"total": len(photos), "unused": sum(1 for p in photos if p not in used)}
    view["topics"] = [{"value": key, "label": label} for key, label in
                      (("usa", "USA news"), ("world", "World news"), ("usa_world", "USA and world news"))]
    return view


# --- photos ----------------------------------------------------------------------------------------

def _load_photos_used() -> dict:
    try:
        value = json.loads(PHOTOS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _pick_photo(folder: str, profile_id: str, used: dict, rng: random.Random) -> str | None:
    """A random photo nobody else has; when every photo is taken, a random one of the least used."""
    photos = folder_photos(folder)
    if not photos:
        return None
    mine = [p for p in photos if used.get(p) == profile_id]
    if mine:
        return rng.choice(mine)
    free = [p for p in photos if p not in used]
    return rng.choice(free or photos)


def _claim_photos(profile_id: str, paths: list[str]) -> None:
    with _lock:
        used = _load_photos_used()
        for path in paths:
            if path:
                used[path] = profile_id
        atomic_write_json(PHOTOS_FILE, used)


# --- plans -----------------------------------------------------------------------------------------

class PageCopy(BaseModel):
    """Gemini's part of a plan."""
    model_config = ConfigDict(extra="ignore")
    bio: str = Field(description="The Page's bio, one or two sentences, at most 180 characters, no hashtags, no emoji, no web address.")
    email_name: str = Field(description="A common first name in lowercase ASCII letters only, 3 to 12 letters, used before the @ of the Page's email.")
    city: str = Field(description="The city for the Page's address.")
    region: str = Field(description="That city's state or region, spelled out in full, e.g. Texas.")
    zip: str = Field(description="A real postal code of that city.")
    area_code: str = Field(default="", description="For a city in the United States, its main telephone area code: 3 digits. Otherwise empty.")


SYSTEM = """You fill in the About section of a Facebook Page that shares {topic}.
Write as the Page itself, in plain English: what it covers and why people follow it.
Never claim to be a real, existing news organisation, and never name a real journalist.
Do not mention the website or an email address in the bio.
For the address, use the place given in "location". If that is a very small town, use the nearest
well-known city in the same state or region instead. Give a real postal code of the city you chose.
For a city in the United States, also give its main telephone area code."""


def _plan_path(profile_id: str) -> Path | None:
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        return None
    return PROFILES_DIR / profile_id / PLAN_FILE


def _config(profile_id: str) -> dict:
    path = _plan_path(profile_id)
    if path is None:
        raise ValueError("Unknown account")
    try:
        return account_store.read(path.parent)
    except (OSError, ValueError):
        raise ValueError("Account not found") from None


def load_plan(profile_id: str) -> dict | None:
    path = _plan_path(profile_id)
    if path is None:
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _save_plan(profile_id: str, record: dict) -> dict:
    path = _plan_path(profile_id)
    if path is None or not path.parent.is_dir():
        raise ValueError("Account not found")
    with _lock:
        atomic_write_json(path, record)
    return record


def exit_location(config: dict) -> dict:
    """Where the account's proxy exits, as last looked up: city, region, country and code."""
    from backend.services.proxy_service import load_proxy_pool
    proxy_id = (config.get("network") or {}).get("proxy_id")
    proxy = next((p for p in load_proxy_pool() if p.get("id") == proxy_id), None) if proxy_id else None
    if not proxy or not (proxy.get("city") or proxy.get("region")):
        raise ValueError("The proxy's exit location is not known yet. Check the proxy on the Proxies page first.")
    return {key: proxy.get(key) for key in ("city", "region", "country", "country_code", "timezone")}


AREA_CODE = re.compile(r"[2-9][0-8]\d")  # North American area codes: no 0/1 first, no 9 second


def fiction_phone(area_code: str, rng: random.Random) -> str:
    """A US number nobody owns: the area code, then 555-0100 to 555-0199 (kept for fiction)."""
    return f"+1 {area_code}-555-01{rng.randrange(100):02d}"


def _phone(value: str) -> str:
    """A phone number as typed into Facebook: digits with an optional leading +, spaces and dashes kept."""
    text = " ".join(str(value or "").split())
    digits = re.sub(r"\D", "", text)
    if text and (not re.fullmatch(r"\+?[\d ()\-.]+", text) or not 7 <= len(digits) <= 15):
        raise ValueError("Not a phone number.")
    return text


def _checked_copy(copy: PageCopy, country_code: str | None) -> PageCopy:
    bio = " ".join(copy.bio.split())
    bio = re.sub(r"https?://\S+|www\.\S+|#\w+", "", bio).strip()
    if len(bio) > MAX_BIO:
        bio = bio[:MAX_BIO].rsplit(" ", 1)[0].rstrip(",;:") + "."
    name = re.sub(r"[^a-z]", "", copy.email_name.lower())[:12]
    zip_code = copy.zip.strip()
    if (country_code or "").upper() == "US":
        zip_code = (re.match(r"\d{5}", zip_code) or [""])[0]
    if len(bio) < 20 or len(name) < 3 or not copy.city.strip():
        raise ValueError("Gemini's answer was not usable; try again.")
    area = re.sub(r"\D", "", copy.area_code or "")
    area = area if (country_code or "").upper() == "US" and AREA_CODE.fullmatch(area) else ""
    return copy.model_copy(update={"bio": bio, "email_name": name, "city": copy.city.strip()[:60],
                                   "region": copy.region.strip()[:60], "zip": zip_code[:12], "area_code": area})


def is_phone_account(config: dict) -> bool:
    from backend.services.android_devices import ANDROID_RUNTIME
    return (config.get("runtime") or {}).get("kind") == ANDROID_RUNTIME


def make_plan(profile_id: str, ai_config, *, kit: dict | None = None, generate=None, rng: random.Random | None = None) -> dict:
    """A new plan for one account, phone or PC, saved and returned. Values the user already edited are replaced."""
    config = _config(profile_id)
    kit = kit or load_kit()
    rng = rng or random.Random()
    fields = kit["fields"]
    if (fields["website"] or fields["email"]) and not kit["websites"]:
        raise ValueError("Add at least one website first.")
    location = exit_location(config)
    if generate is None:
        from backend.services.ai.generate import generate_json
        generate = generate_json
    answer = generate(ai_config, system=SYSTEM.format(topic=TOPICS[kit["topic"]]), schema=PageCopy, action="page_info",
                      context={"page_name": config.get("name") or "", "topic": TOPICS[kit["topic"]], "location": location})
    copy = _checked_copy(answer if isinstance(answer, PageCopy) else PageCopy.model_validate(answer),
                         location.get("country_code"))
    previous = load_plan(profile_id) or {}
    website = (previous.get("plan") or {}).get("website")
    if website not in kit["websites"]:
        website = rng.choice(kit["websites"]) if kit["websites"] else ""
    used = _load_photos_used()
    old_phone = (previous.get("plan") or {}).get("phone") or ""
    # A new plan keeps the account's phone while its area code still fits the planned city.
    phone = old_phone if copy.area_code and f"+1 {copy.area_code}-" in old_phone else (
        fiction_phone(copy.area_code, rng) if copy.area_code else "")
    plan = {
        "bio": copy.bio,
        "website": website,
        "email": f"{copy.email_name}@{website}" if website else "",
        "phone": phone,
        "address": {"street": copy.city, "city": copy.city, "region": copy.region,
                    "country": location.get("country") or "", "zip": copy.zip},
        "profile_photo": _pick_photo(kit["profile_folder"], profile_id, used, rng) if fields["profile_photo"] else None,
        "cover_photo": _pick_photo(kit["cover_folder"], profile_id, used, rng) if fields["cover_photo"] else None,
        "topic": kit["topic"],
    }
    if fields["profile_photo"] and not plan["profile_photo"]:
        raise ValueError("The profile photo folder has no JPEG or PNG photos.")
    if fields["cover_photo"] and not plan["cover_photo"]:
        raise ValueError("The cover photo folder has no JPEG or PNG photos.")
    record = {"profile_id": profile_id, "page_name": config.get("name") or "", "plan": plan,
              "fields": dict(fields), "location": location, "made_at": _now(),
              "status": "planned", "last_run": previous.get("last_run")}
    _claim_photos(profile_id, [plan["profile_photo"], plan["cover_photo"]])
    return _save_plan(profile_id, record)


def edit_plan(profile_id: str, changes: dict) -> dict:
    """The user's own corrections to a plan before it runs."""
    record = load_plan(profile_id)
    if not record:
        raise ValueError("Make a plan for this account first.")
    plan = dict(record["plan"])
    if "bio" in changes:
        bio = " ".join(str(changes["bio"] or "").split())
        if len(bio) > 255:
            raise ValueError("Facebook allows a bio of at most 255 characters.")
        plan["bio"] = bio
    if "website" in changes:
        website = _domain(changes["website"]) if changes["website"] else ""
        if changes["website"] and not website:
            raise ValueError("Not a website.")
        plan["website"] = website
    if "email" in changes:
        email = str(changes["email"] or "").strip().lower()
        if email and not re.fullmatch(r"[a-z0-9._%+-]{1,64}@[a-z0-9.-]+\.[a-z]{2,24}", email):
            raise ValueError("Not an email address.")
        plan["email"] = email
    if "phone" in changes:
        plan["phone"] = _phone(changes["phone"])
    if "address" in changes and isinstance(changes["address"], dict):
        address = dict(plan.get("address") or {})
        for key in ("street", "city", "region", "country", "zip"):
            if key in changes["address"]:
                address[key] = " ".join(str(changes["address"][key] or "").split())[:80]
        plan["address"] = address
    if "fields" in changes and isinstance(changes["fields"], dict):
        record["fields"] = {field: bool(changes["fields"].get(field, record["fields"].get(field))) for field in FIELDS}
    record["plan"] = plan
    record["edited_at"] = _now()
    return _save_plan(profile_id, record)


DONE = ("filled", "already_set", "replaced")


class AlreadyFilled(ValueError):
    """Every selected field has a successful result from a previous run."""


def done_fields(record: dict) -> set[str]:
    """Fields an earlier run filled or found already on the Page: not opened again."""
    results = (record.get("last_run") or {}).get("fields") or {}
    return {field for field, outcome in results.items() if outcome in DONE}


def runnable(record: dict, overwrite: bool = False) -> dict:
    """What the runner gets: the chosen fields that have a value and are not done yet; with
    `overwrite`, every chosen field, since each one is replaced."""
    plan, fields = record["plan"], record["fields"]
    done = set() if overwrite else done_fields(record)
    address = plan.get("address") or {}
    values = {
        "bio": plan.get("bio"), "website": plan.get("website"), "email": plan.get("email"),
        "phone": plan.get("phone"),
        "address": address if address.get("city") and address.get("street") else None,
        "profile_photo": plan.get("profile_photo"), "cover_photo": plan.get("cover_photo"),
    }
    selected = {field for field in FIELDS if fields.get(field)}
    if selected and selected <= done:
        raise AlreadyFilled("This Page already has every chosen field.")
    chosen = {field: values[field] for field in FIELDS if field in selected and values[field] and field not in done}
    for field in ("profile_photo", "cover_photo"):
        if field in chosen and not Path(chosen[field]).is_file():
            raise ValueError(f"The {field.replace('_', ' ')} file is missing: {chosen[field]}")
    if not chosen:
        raise ValueError("Nothing to fill: choose at least one field with a value.")
    return chosen


# --- runs ------------------------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_page_info_batch(batch: dict) -> bool:
    return str(batch.get("batch_id", "")).startswith(BATCH_PREFIX)


def open_run(queue: dict, profile_id: str) -> dict | None:
    for batch in queue.get("daily_batches") or []:
        if not is_page_info_batch(batch):
            continue
        for post in batch.get("posts") or []:
            for execution in post.get("executions") or []:
                if execution.get("profile_id") == profile_id and execution.get("status") in OPEN_STATUSES:
                    return execution
    return None


def add_run(queue: dict, profile_id: str, now: datetime) -> dict:
    """One Fill Page info item for this account in today's Page info batch, which starts right away."""
    day = now.astimezone().date().isoformat()
    batch_id = f"{BATCH_PREFIX}{day}"
    batches = queue.setdefault("daily_batches", [])
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        batch = {
            "batch_id": batch_id, "name": f"Fill Page info · {day}", "created_at": now.isoformat(),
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
        "stage_history": [{"stage": "pending", "timestamp": stamp, "reason": "page_info_requested"}],
        "preparation_mode": "off", "preparation_status": "not_requested",
        "retry_count": 0, "error": None, "published_at": None, "logs": [],
        "page_info": True,
    }
    batch["posts"].append({
        "post_id": f"page_info_{index + 1}", "type": "warming", "media_file": "", "base_caption": "",
        "first_comment": None, "scrolls": 1, "warming_options": dict(RUN_OPTIONS),
        "ai_spin": False, "executions": [execution],
    })
    return execution


def mark_queued(profile_id: str, execution_id: str) -> None:
    record = load_plan(profile_id)
    if record:
        record.update(status="queued", execution_id=execution_id, queued_at=_now())
        _save_plan(profile_id, record)


SHARED_PHOTOS = "page_info"  # under the shared media folder, which every browser container mounts
CONTAINER_MEDIA = "/data/shared_media"


def _run_photo_dir() -> Path:
    from backend.config import SHARED_MEDIA_DIR
    return SHARED_MEDIA_DIR / SHARED_PHOTOS


def _share_photos(values: dict, execution_id: str) -> dict:
    """A PC run's photos, copied where its browser container can open them; the values then name
    the copies as the container sees them."""
    import shutil
    folder = _run_photo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    shared = dict(values)
    for field in ("profile_photo", "cover_photo"):
        if field in shared:
            source = Path(shared[field])
            name = f"{execution_id}_{field}{source.suffix.lower()}"
            shutil.copyfile(source, folder / name)
            shared[field] = f"{CONTAINER_MEDIA}/{SHARED_PHOTOS}/{name}"
    return shared


def remove_shared_photos(execution_id: str) -> None:
    folder = _run_photo_dir()
    for path in folder.glob(f"{execution_id}_*") if folder.is_dir() else []:
        try:
            path.unlink()
        except OSError:
            pass


def runner_plan_file(profile_id: str, execution_id: str) -> Path:
    """Writes what the runner fills to a file of its own in the run's evidence folder."""
    record = load_plan(profile_id)
    if not record:
        raise ValueError("This account has no Page info plan.")
    overwrite = load_kit()["overwrite"]
    values = runnable(record, overwrite)
    if not is_phone_account(_config(profile_id)):
        values = _share_photos(values, execution_id)
    if overwrite:
        values["overwrite"] = True  # not a field: the runners only read fields by name
    folder = PROFILES_DIR / profile_id / "automation_evidence" / execution_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "page_info_plan.json"
    atomic_write_json(path, values)
    return path


def record_result(profile_id: str, execution_id: str, status: str, result: dict | None, error: str | None = None) -> None:
    """The run's outcome, field by field, kept with the plan. Never raises into result handling."""
    remove_shared_photos(execution_id)
    try:
        record = load_plan(profile_id)
        if not record:
            return
        # A run skips fields that are done, so keep each field's latest outcome beside this run's.
        fields = dict((record.get("last_run") or {}).get("fields") or {})
        fields.update((result or {}).get("fields") or {})
        if status == "completed":
            chosen = [name for name in FIELDS if (record.get("fields") or {}).get(name, True)]
            failed = [name for name in chosen if name in fields and fields[name] not in DONE]
            record["status"] = "partial" if failed else "done"
        else:
            record["status"] = "failed"
        record["last_run"] = {"at": _now(), "execution_id": execution_id, "fields": fields,
                              "error": error or (result or {}).get("reason")}
        _save_plan(profile_id, record)
    except Exception as failure:
        print(f"[Page info] Could not save the run result for {profile_id}: {failure}")


def plan_view(profile_id: str) -> dict:
    record = load_plan(profile_id)
    if not record:
        return {"profile_id": profile_id, "status": "none"}
    return record
