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
    folder: str
    # The Pages to export, in no particular order; None exports every Page.
    page_ids: Optional[list[str]] = None


class NewAdmin(BaseModel):
    uid: str


class WorkingPage(BaseModel):
    page_id: Optional[str] = None


def _refused(error: PageError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(error))


@router.get("/pages")
def list_pages() -> dict:
    """Every Page with its admins and where each is, and suggested Pages from accounts' readings."""
    return pages.overview()


@router.get("/pages/names")
def page_names() -> list[dict]:
    """Each Page's ID, name and status only: cheap, for labelling accounts with their working Page."""
    return [{"page_id": page["page_id"], "name": page["name"], "status": page["status"]} for page in library.pages()]


@router.post("/pages/export")
def export_pages(body: PageExport) -> dict:
    """Writes the Pages, one row per Page and admin with where each admin is, into a CSV file in the
    chosen folder. Import reads the same file."""
    try:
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


@router.get("/pages/{page_id}/admins/{uid}/restore-options")
def restore_options(page_id: str, uid: str) -> dict:
    """The admin's backups and the free Android users a restore could write into."""
    try:
        return restore.options(page_id, uid)
    except PageError as error:
        raise _refused(error) from error


@router.post("/pages/{page_id}/admins/{uid}/restore")
def restore_admin(page_id: str, uid: str, body: RestoreAdmin) -> dict:
    """Restores the admin's backup into a free Android user; the account is created when it succeeds."""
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
    return [{key: entry[key] for key in ("profile_id", "name", "uid", "page_id", "state")} | {"where": entry["where"]["label"]}
            for entry in pages.accounts()]


@router.put("/accounts/{profile_id}/page")
def set_working_page(profile_id: str, body: WorkingPage) -> dict:
    try:
        return pages.set_working_page(profile_id, body.page_id)
    except PageError as error:
        raise _refused(error) from error
