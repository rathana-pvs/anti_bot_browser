"""Page Manager routes. Desktop-only: the module registry refuses them through the web gateway."""
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.modules.page_manager import library, pages, restore, transfer
from backend.modules.page_manager.library import PageError

router = APIRouter(prefix="/api/page-manager", tags=["page-manager"])


class NewPage(BaseModel):
    # The Page's link or ID; empty when it is not known yet (the Page gets a local ID until it is).
    page_id: str = ""
    name: str
    username: Optional[str] = None
    category: Optional[str] = None
    group_name: Optional[str] = None
    notes: str = ""
    tags: list[str] = []
    followers: Optional[int] = None
    # Accounts that work as this Page from now on (a suggestion's accounts, say).
    profile_ids: list[str] = []


class PageChanges(BaseModel):
    link: Optional[str] = None
    name: Optional[str] = None
    username: Optional[str] = None
    category: Optional[str] = None
    group_name: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[list[str]] = None
    status: Optional[str] = None


class PageExport(BaseModel):
    # A folder on this PC; None (a browser) returns the CSV text to download instead.
    folder: Optional[str] = None
    # The Pages to export, in no particular order; None exports every Page.
    page_ids: Optional[list[str]] = None


class NewAdmin(BaseModel):
    uid: str


class WorkingPage(BaseModel):
    page_id: Optional[str] = None


class CreateOnPhone(BaseModel):
    profile_id: str
    name: str
    category: str
    # The person checked the phone after an uncertain run and no Page was made.
    confirm_retry: bool = False
    # Every screen up to Create, then out again: nothing is made.
    rehearse: bool = False


class CreateOnPhoneStates(BaseModel):
    profile_ids: list[str]


class SwitchOnPhone(BaseModel):
    profile_ids: list[str]


def _refused(error: PageError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(error))


@router.get("/pages")
def list_pages() -> dict:
    """Every Page with its admins and where each is, and suggested Pages from accounts' readings."""
    return pages.overview()


@router.get("/pages/names")
def page_names() -> list[dict]:
    """Each Page's ID, name, status and current admin UIDs: cheap, for labelling accounts with their
    working Page, or with a Page they are an admin of when they work as none."""
    return [{"page_id": page["page_id"], "name": page["name"], "status": page["status"],
             "admins": [row["uid"] for row in page["admin_rows"] if row["removed_at"] is None]}
            for page in library.pages()]


@router.post("/pages/export")
def export_pages(body: PageExport) -> dict:
    """Writes the Pages, one row per Page and admin with where each admin is, into a CSV file in the
    chosen folder. Import reads the same file."""
    try:
        if body.folder is None:
            return transfer.export_as_text(body.page_ids)
        return transfer.export_to_folder(Path(body.folder), body.page_ids)
    except PageError as error:
        raise _refused(error) from error


class PageImport(BaseModel):
    csv: str


@router.post("/pages/import")
def import_pages(body: PageImport) -> dict:
    """Adds and fills Pages from a Page export's CSV. Never removes anything."""
    try:
        return transfer.import_csv(body.csv)
    except PageError as error:
        raise _refused(error) from error


@router.post("/pages")
def create_page(body: NewPage) -> dict:
    try:
        page = library.create_page(body.page_id, body.name, username=body.username, category=body.category,
                                   group_name=body.group_name, notes=body.notes, tags=body.tags,
                                   followers=body.followers)
        for profile_id in body.profile_ids:
            pages.set_working_page(profile_id, page["page_id"])
    except PageError as error:
        raise _refused(error) from error
    return page


@router.patch("/pages/{page_id}")
def update_page(page_id: str, body: PageChanges) -> dict:
    try:
        changes = body.model_dump(exclude_unset=True)
        link = changes.pop("link", None)
        if link is not None:
            page_id = pages.change_link(page_id, link)
        return library.update_page(page_id, changes)
    except PageError as error:
        raise _refused(error) from error


@router.delete("/pages/{page_id}")
def delete_page(page_id: str) -> dict:
    try:
        pages.delete_page(page_id)
    except PageError as error:
        raise _refused(error) from error
    return {"deleted": page_id}


@router.get("/pages/{page_id}/followers")
def follower_history(page_id: str) -> list[dict]:
    """The Page's follower count as warming visits read it, oldest first."""
    return library.follower_history(page_id)


@router.post("/pages/{page_id}/admins")
def add_admin(page_id: str, body: NewAdmin) -> dict:
    try:
        return library.add_admin(page_id, body.uid)
    except PageError as error:
        raise _refused(error) from error


@router.delete("/pages/{page_id}/admins/{uid}")
def remove_admin(page_id: str, uid: str) -> dict:
    try:
        pages.remove_admin(page_id, uid)
    except PageError as error:
        raise _refused(error) from error
    return {"removed": uid}


@router.post("/read-pc-identities")
def read_pc_identities() -> dict:
    """Reads each PC account's UID and acting Page from its browser on this machine."""
    return pages.read_pc_identities()


class RestoreAdmin(BaseModel):
    source: str
    backup_id: str
    phone: str
    user_id: int
    user_serial: int
    account_name: str
    # A user with an account: the person confirmed that the restore replaces it.
    replace_account: bool = False


@router.get("/pages/{page_id}/admins/{uid}/restore-options")
def restore_options(page_id: str, uid: str) -> dict:
    """The admin's backups and the Android users a restore could write into."""
    try:
        return restore.options(page_id, uid)
    except PageError as error:
        raise _refused(error) from error


@router.post("/pages/{page_id}/admins/{uid}/restore")
def restore_admin(page_id: str, uid: str, body: RestoreAdmin) -> dict:
    """Restores the admin's backup into an Android user; the account is created when it succeeds."""
    try:
        job = restore.start(page_id, uid, **body.model_dump())
    except PageError as error:
        raise _refused(error) from error
    return {"job_id": job["id"], "state": job.get("state")}


@router.get("/candidates")
def list_candidates() -> list[dict]:
    """Identities that can be added as admins, with the account that is each, if any."""
    return pages.candidates()


@router.get("/accounts")
def list_accounts() -> list[dict]:
    """Active accounts with their UID and working Page, to choose from when adding one to a Page."""
    return [{key: entry[key] for key in ("profile_id", "name", "uid", "page_id", "state")}
            | {"where": entry["where"]["label"], "surface": entry["where"]["surface"]}
            for entry in pages.accounts()]


@router.put("/accounts/{profile_id}/page")
def set_working_page(profile_id: str, body: WorkingPage) -> dict:
    try:
        return pages.set_working_page(profile_id, body.page_id)
    except PageError as error:
        raise _refused(error) from error


class NameRequest(BaseModel):
    ai: dict
    count: int = 1
    # letters (NTN), letters_word (NTN News) or words (Daily Lens News).
    style: str = "letters_word"
    topic: str = "news"
    # Names already chosen in the dialog, never suggested again.
    avoid: list[str] = []


@router.post("/create-on-phone/names")
async def suggest_page_names(body: NameRequest) -> dict:
    """New Page names from Gemini, none already in Page Manager."""
    import asyncio

    from backend.services import page_create
    from backend.services.ai.request import AIConfig
    try:
        ai = AIConfig.model_validate(body.ai)
        names = await asyncio.to_thread(page_create.suggest_names, ai, body.count, body.style, body.topic, body.avoid[:200])
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    except Exception as error:  # Gemini down, out of quota, or unreachable
        raise HTTPException(status_code=502, detail=f"Gemini did not answer: {error}"[:300]) from None
    return {"names": names}


def _create_state(profile_id: str, queue: dict) -> dict:
    from backend.services import page_create
    return {**page_create.view(profile_id, queue), "blocked_reason": page_create.ready_reason(profile_id, queue)}


@router.get("/create-on-phone/{profile_id}")
def create_on_phone_state(profile_id: str) -> dict:
    """The account's last Create Page run, and why another cannot start now (None when it can)."""
    from backend.services.queue_service import load_recent_queue
    # Open runs are unfinished work, which the recent queue always holds; the full history is not needed.
    return _create_state(profile_id, load_recent_queue())


@router.post("/create-on-phone/states")
def create_on_phone_states(body: CreateOnPhoneStates) -> dict:
    """Every listed account's last Create Page run, reading the queue once rather than once per account."""
    from backend.services.queue_service import load_recent_queue
    queue = load_recent_queue()
    return {"states": {profile_id: _create_state(profile_id, queue) for profile_id in dict.fromkeys(body.profile_ids[:500])}}


@router.post("/create-on-phone")
async def create_on_phone(body: CreateOnPhone) -> dict:
    """Queues one Create Page run: the phone account makes the Page and switches into it. The Page joins
    Page Manager when the run reports it made."""
    import asyncio
    from datetime import datetime, timezone

    from backend.services import page_create
    from backend.services.automation_service import dispatch_pending_queue
    from backend.services.queue_service import load_posting_queue, save_posting_queue, with_queue_claim_lock

    try:
        name, category = page_create.clean_values(body.name, body.category)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None

    def enqueue() -> dict:
        queue = load_posting_queue()
        reason = page_create.ready_reason(body.profile_id, queue, body.confirm_retry)
        if reason:
            raise HTTPException(status_code=400, detail=reason)
        execution = page_create.add_run(queue, body.profile_id, datetime.now(timezone.utc))
        if not save_posting_queue(queue):
            raise HTTPException(status_code=500, detail="Could not save the queue")
        page_create.mark_queued(body.profile_id, execution["execution_id"], name, category, body.rehearse)
        return execution

    for attempt in range(10):
        try:
            execution = await asyncio.to_thread(with_queue_claim_lock, enqueue)
            break
        except RuntimeError as error:
            if str(error) != "queue_claim_in_progress" or attempt == 9:
                raise HTTPException(status_code=503, detail="The queue is busy; try again in a moment.") from error
            await asyncio.sleep(0.3)
    asyncio.create_task(dispatch_pending_queue())
    return {"profile_id": body.profile_id, "execution_id": execution["execution_id"], "name": name, "category": category,
            "rehearse": body.rehearse}


async def _queue_phone_runs(profile_ids: list[str], service) -> dict:
    """One run per account through `service` (its `ready_reason` and `add_run`), saved in one queue write.
    Accounts that cannot run now are listed with why."""
    import asyncio
    from datetime import datetime, timezone

    from backend.services.automation_service import dispatch_pending_queue
    from backend.services.queue_service import load_posting_queue, save_posting_queue, with_queue_claim_lock

    wanted = list(dict.fromkeys(profile_id for profile_id in profile_ids if profile_id))
    if not wanted:
        raise HTTPException(status_code=400, detail="Choose at least one account.")

    def enqueue() -> tuple[list[dict], dict[str, str]]:
        queue = load_posting_queue()
        now = datetime.now(timezone.utc)
        queued, refused = [], {}
        for profile_id in wanted:
            reason = service.ready_reason(profile_id, queue)
            if reason:
                refused[profile_id] = reason
                continue
            execution = service.add_run(queue, profile_id, now)
            queued.append({"profile_id": profile_id, "execution_id": execution["execution_id"]})
        if queued and not save_posting_queue(queue):
            raise HTTPException(status_code=500, detail="Could not save the queue")
        return queued, refused

    for attempt in range(10):
        try:
            queued, refused = await asyncio.to_thread(with_queue_claim_lock, enqueue)
            break
        except RuntimeError as error:
            if str(error) != "queue_claim_in_progress" or attempt == 9:
                raise HTTPException(status_code=503, detail="The queue is busy; try again in a moment.") from error
            await asyncio.sleep(0.3)
    if queued:
        asyncio.create_task(dispatch_pending_queue())
    return {"queued": queued, "refused": refused}


@router.post("/switch-on-phone")
async def switch_on_phone(body: SwitchOnPhone) -> dict:
    """Queues one Switch to Page run per account: an account acting as the person switches into its first
    Page; one already on a Page is marked done without a tap. Accounts that cannot run now are listed with why."""
    from backend.services import page_switch
    return await _queue_phone_runs(body.profile_ids, page_switch)


@router.post("/check-followers-on-phone")
async def check_followers_on_phone(body: SwitchOnPhone) -> dict:
    """Queues one Check followers run per account: the phone opens the account's profile, reads its Page's
    follower count once (no browsing) and Page Manager adds it to the Page's follower history."""
    from backend.services import followers_check
    return await _queue_phone_runs(body.profile_ids, followers_check)
