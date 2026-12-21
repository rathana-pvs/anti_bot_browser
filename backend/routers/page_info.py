"""Fill Page info: the saved kit, a plan per account, and runs on many accounts at once."""

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.config import PROFILES_DIR
from backend.services import account_hold, page_info
from backend.services.ai.request import AIConfig
from backend.stores import accounts as account_store

router = APIRouter(prefix="/api/page-info", tags=["page-info"])
MAX_ACCOUNTS = 200


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_ids: list[str] = Field(min_length=1, max_length=MAX_ACCOUNTS)
    ai: AIConfig


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_ids: list[str] = Field(min_length=1, max_length=MAX_ACCOUNTS)


@router.get("/kit")
def get_kit():
    return page_info.kit_view()


@router.put("/kit")
def put_kit(payload: dict = Body(...)):
    try:
        return page_info.save_kit(payload)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


@router.get("/plans")
def get_plans(ids: str = ""):
    wanted = [item for item in ids.split(",") if item][:MAX_ACCOUNTS]
    return {"plans": [page_info.plan_view(profile_id) for profile_id in wanted]}


@router.post("/plans")
def make_plans(request: PlanRequest):
    """A fresh plan for each account; one Gemini answer each. An account that fails keeps its old plan."""
    kit = page_info.load_kit()
    plans, errors = [], {}
    for profile_id in dict.fromkeys(request.profile_ids):
        try:
            plans.append(page_info.make_plan(profile_id, request.ai, kit=kit))
        except ValueError as error:
            errors[profile_id] = str(error)
        except Exception as error:  # a provider outage for one account should not lose the others
            errors[profile_id] = f"{type(error).__name__}: {error}"[:300]
    return {"plans": plans, "errors": errors}


@router.patch("/plans/{profile_id}")
def patch_plan(profile_id: str, payload: dict = Body(...)):
    try:
        return page_info.edit_plan(profile_id, payload)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


@router.post("/run")
async def run(request: RunRequest):
    """One Fill Page info item per account in the queue; accounts already waiting for one are left as they are."""
    from backend.services.automation_service import dispatch_pending_queue
    from backend.services.queue_service import load_posting_queue, save_posting_queue, with_queue_claim_lock

    ready, errors = [], {}
    for profile_id in dict.fromkeys(request.profile_ids):
        try:
            config = account_store.read(PROFILES_DIR / profile_id)
        except (OSError, ValueError):
            errors[profile_id] = "Account not found"
            continue
        if account_hold.on_hold(config):
            errors[profile_id] = "The account is on hold; release it first."
            continue
        record = page_info.load_plan(profile_id)
        if not record:
            errors[profile_id] = "Make a plan for this account first."
            continue
        try:
            page_info.runnable(record, page_info.load_kit()["overwrite"])
        except ValueError as error:
            errors[profile_id] = str(error)
            continue
        ready.append(profile_id)

    def enqueue():
        queue = load_posting_queue()
        out = {}
        for profile_id in ready:
            existing = page_info.open_run(queue, profile_id)
            out[profile_id] = (existing, False) if existing else (page_info.add_run(queue, profile_id, datetime.now(timezone.utc)), True)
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
        page_info.mark_queued(profile_id, execution["execution_id"])
    if any(created for _, created in queued.values()):
        asyncio.create_task(dispatch_pending_queue())
    return {"queued": {pid: {"execution_id": ex["execution_id"], "created": created} for pid, (ex, created) in queued.items()},
            "errors": errors}
