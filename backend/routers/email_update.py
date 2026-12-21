"""Update email: the Yandex mailbox pool, each account's Facebook password, and runs on many phone accounts."""

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.services import email_update

router = APIRouter(prefix="/api/email-update", tags=["email-update"])
MAX_ACCOUNTS = 200


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=200_000)


class TestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    addresses: list[str] | None = Field(default=None, max_length=email_update.MAX_IMPORT)


class PasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(default="", max_length=email_update.MAX_PASSWORD)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_ids: list[str] = Field(min_length=1, max_length=MAX_ACCOUNTS)


@router.get("/mailboxes")
def get_mailboxes():
    return email_update.pool_view()


@router.post("/mailboxes/import")
async def import_mailboxes(request: ImportRequest):
    """``address|app_password`` lines; each login is tested once before it is saved."""
    try:
        return await asyncio.to_thread(email_update.import_mailboxes, request.text)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


@router.post("/mailboxes/test")
async def test_mailboxes(request: TestRequest):
    return await asyncio.to_thread(email_update.test_mailboxes, request.addresses)


@router.delete("/mailboxes/{address}")
def delete_mailbox(address: str):
    try:
        return email_update.remove_mailbox(address)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from None


@router.get("/accounts")
def get_accounts(ids: str = ""):
    wanted = [item for item in ids.split(",") if item][:MAX_ACCOUNTS]
    return {"accounts": [email_update.view(profile_id) for profile_id in wanted]}


@router.put("/accounts/{profile_id}/password")
def put_password(profile_id: str, request: PasswordRequest):
    try:
        saved = email_update.set_password(profile_id, request.password)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    return {"profile_id": profile_id, "has_password": saved}


@router.post("/run")
async def run(request: RunRequest):
    """One Update email item per account in the queue; accounts already waiting for one are left as they are."""
    from backend.services.automation_service import dispatch_pending_queue
    from backend.services.queue_service import load_posting_queue, save_posting_queue, with_queue_claim_lock

    ready, errors = [], {}
    for profile_id in dict.fromkeys(request.profile_ids):
        reason = email_update.ready_reason(profile_id)
        if not reason:
            try:
                email_update.assign(profile_id)  # picked now, so the dialog shows each account's email
            except ValueError as error:
                reason = str(error)
        if reason:
            errors[profile_id] = reason
        else:
            ready.append(profile_id)

    def enqueue():
        queue = load_posting_queue()
        out = {}
        for profile_id in ready:
            existing = email_update.open_run(queue, profile_id)
            out[profile_id] = (existing, False) if existing else (
                email_update.add_run(queue, profile_id, datetime.now(timezone.utc)), True)
        if any(created for _, created in out.values()) and not save_posting_queue(queue):
            raise HTTPException(status_code=500, detail="Could not save the queue")
        return out

    queued = {}
    if ready:
        for attempt in range(10):
            try:
                queued = await asyncio.to_thread(with_queue_claim_lock, enqueue)
                break
            except RuntimeError as error:
                if str(error) != "queue_claim_in_progress" or attempt == 9:
                    raise HTTPException(status_code=503, detail="The queue is busy; try again in a moment.") from error
                await asyncio.sleep(0.3)
    for profile_id, (execution, _) in queued.items():
        email_update.mark_queued(profile_id, execution["execution_id"])
    if any(created for _, created in queued.values()):
        asyncio.create_task(dispatch_pending_queue())
    return {"queued": {pid: {"execution_id": ex["execution_id"], "created": created} for pid, (ex, created) in queued.items()},
            "errors": errors}
