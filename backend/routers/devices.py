import asyncio
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from backend.http_cache import etag_json
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from backend.security import websocket_token_valid
from backend.services import android_clean, android_devices, android_files, android_live, android_network, android_ownership, android_setup, proxy_change
from backend.services.adb_client import AdbError, AdbUnavailable


router = APIRouter(prefix="/api/devices", tags=["devices"])

SCREEN_POLL_S = 2.0
JOB_WATCH_INTERVAL_S = 1.0
SWITCH_FOLLOW_INTERVAL_S = 0.5
SCREEN_WAKE_GRACE_S = 10.0
# Text copied from a phone to the PC; longer text is cut.
CLIPBOARD_MAX_CHARS = 100_000
# While a viewer is open, text copied on the phone reaches the PC within this time.
CLIPBOARD_POLL_S = 1.5
# Time for the app on screen to copy its selection after the Copy key.
COPY_KEY_WAIT_S = 0.4


class PhoneFilePathRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


class DeviceRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=80)


class UserImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    # Empty: the account takes its Facebook name once the phone shows who is logged in.
    name: str = Field(default="", max_length=120)
    group: str = Field(default="", max_length=80)
    proxy_id: str | None = Field(default=None, min_length=1, max_length=120)
    # The person confirmed a second account for an identity that is already an account elsewhere.
    share_identity: bool = False


class TimezoneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    timezone: str = Field(min_length=1, max_length=64)


class DeviceSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    one_account_at_a_time: bool | None = None
    switch_from_app_only: bool | None = None
    active_hours: bool | None = None
    auto_warming: bool | None = None


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=40)


class ProxyChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    proxy_id: str = Field(min_length=1, max_length=120)


class MakePrimaryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: str | None = Field(default=None, pattern=r"^\d{4}$")
    forgot_pin: bool = False


class PinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pin: str | None = Field(default=None, pattern=r"^\d{4}$")


class SwitchUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int = Field(ge=0)


def _call(action):
    try:
        return action()
    except android_devices.DeviceNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except android_devices.IdentityTaken as exc:
        # Before ValueError: the form needs the owner and its proxy to offer a second account on it.
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except android_ownership.WrongPin as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AdbUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AdbError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
def list_devices(request: Request):
    # Polled every 20 s on every page; an unchanged list comes back as 304 with no body. Each phone is
    # read once after it connects; after that only `GET /{serial}/health` (opening it) reads it again.
    return etag_json(request, android_devices.list_devices())


@router.get("/{serial}/health")
def read_device_health(serial: str):
    """Reads one phone's battery, storage, root and the rest now: the Devices screen opened it."""
    return _call(lambda: android_devices.read_device_health(serial))


@router.post("/{serial}/scan")
def scan_device(serial: str, full: bool = False):
    return _call(lambda: android_devices.scan_device(serial, full))


@router.put("/{serial}")
def rename_device(serial: str, request: DeviceRenameRequest):
    return _call(lambda: android_devices.rename_device(serial, request.label))


@router.delete("/{serial}")
def forget_device(serial: str):
    _call(lambda: android_devices.forget_device(serial))
    return {"success": True}


@router.post("/{serial}/switch-user")
def switch_user(serial: str, request: SwitchUserRequest):
    return _call(lambda: android_devices.switch_user(serial, request.user_id))


@router.get("/accounts/{profile_id}/network")
def account_network(profile_id: str):
    return _call(lambda: android_network.network_status(profile_id))


@router.post("/accounts/{profile_id}/network/verify")
def verify_account_network(profile_id: str):
    return _call(lambda: android_network.verify(profile_id))


@router.post("/accounts/{profile_id}/open")
def open_account(profile_id: str):
    return _call(lambda: android_network.open_account(profile_id))


@router.get("/accounts/{profile_id}/setup")
def setup_progress(profile_id: str):
    return _call(lambda: android_setup.progress(profile_id))


@router.post("/accounts/{profile_id}/setup")
def start_setup(profile_id: str):
    return _call(lambda: android_setup.start(profile_id))


@router.post("/accounts/{profile_id}/setup/get-ready")
def get_facebook_ready(profile_id: str):
    return _call(lambda: android_setup.start_get_ready(profile_id))


@router.post("/accounts/{profile_id}/setup/login-done")
def confirm_login(profile_id: str):
    return _call(lambda: android_setup.confirm_login(profile_id))


@router.post("/accounts/{profile_id}/proxy")
def replace_proxy(profile_id: str, request: ProxyChangeRequest):
    # Changing a phone account's proxy switches the phone to it, so never while a job runs.
    try:
        reason = proxy_change.running_reason(profile_id)
    except (OSError, ValueError):
        reason = None
    if reason:
        raise HTTPException(status_code=409, detail=reason)
    return _call(lambda: android_ownership.replace_proxy(profile_id, request.proxy_id))


@router.get("/accounts/{profile_id}/files")
def list_phone_files(profile_id: str):
    return _call(lambda: android_files.list_files(profile_id))


@router.post("/accounts/{profile_id}/files", status_code=201)
async def copy_phone_file(profile_id: str, file: UploadFile = File(...)):
    """One photo or video per request, so the app can show each file's own result."""
    name = Path((file.filename or "").replace("\\", "/")).name
    _call(lambda: android_files.mime_for(name))
    fd, temp = tempfile.mkstemp(prefix="phone-copy-", suffix=Path(name).suffix.lower())
    try:
        with os.fdopen(fd, "wb") as out:
            await run_in_threadpool(shutil.copyfileobj, file.file, out, 1024 * 1024)
        return await run_in_threadpool(lambda: _call(lambda: android_files.copy_file(profile_id, Path(temp), name)))
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


@router.post("/accounts/{profile_id}/files/from-path", status_code=201)
def copy_phone_file_from_path(profile_id: str, request: PhoneFilePathRequest):
    """A file dropped from this computer, given by its path (this API is loopback-only)."""
    return _call(lambda: android_files.copy_local_file(profile_id, request.path))


@router.delete("/accounts/{profile_id}/files/{file_id}")
def remove_phone_file(profile_id: str, file_id: str):
    return _call(lambda: android_files.remove_file(profile_id, file_id))


@router.post("/accounts/{profile_id}/clean")
def clean_phone_account(profile_id: str):
    """Starts clearing every app's data and the gallery in the account's Android user, then forgets
    the account. Runs in the background; returns its progress at once."""
    return _call(lambda: android_clean.start(profile_id))


@router.get("/accounts/{profile_id}/clean")
def clean_progress(profile_id: str):
    return _call(lambda: android_clean.progress(profile_id))


@router.post("/{serial}/users", status_code=201)
def create_user(serial: str, request: CreateUserRequest):
    return _call(lambda: android_devices.create_android_user(serial, request.name))


@router.post("/{serial}/users/{user_id}/adopt", status_code=201)
def adopt_user(serial: str, user_id: int):
    return _call(lambda: android_ownership.import_from_phone(serial, user_id))


@router.post("/{serial}/make-primary")
def make_primary(serial: str, request: MakePrimaryRequest):
    return _call(lambda: android_ownership.make_primary(serial, request.pin, request.forgot_pin))


@router.put("/{serial}/pin")
def set_pin(serial: str, request: PinRequest):
    return _call(lambda: android_ownership.set_pin(serial, request.pin))


@router.put("/{serial}/settings")
def update_device_settings(serial: str, request: DeviceSettingsRequest):
    return _call(lambda: android_devices.update_device_settings(
        serial, request.one_account_at_a_time, request.switch_from_app_only, request.active_hours,
        request.auto_warming))


@router.post("/{serial}/restart")
def restart_phone(serial: str):
    _call(lambda: android_devices.restart_phone(serial))
    return {"success": True}


@router.get("/{serial}/running-users")
def running_users(serial: str):
    return _call(lambda: android_devices.running_users(serial))


@router.post("/{serial}/stop-users")
def stop_all_users(serial: str):
    return _call(lambda: android_devices.stop_all_users(serial))


@router.post("/{serial}/timezone")
def set_timezone(serial: str, request: TimezoneRequest):
    return _call(lambda: android_devices.set_timezone(serial, request.timezone))


@router.post("/{serial}/users/{user_id}/import", status_code=201)
def import_user(serial: str, user_id: int, request: UserImportRequest):
    return _call(lambda: android_devices.import_user(serial, user_id, request.name, request.group, request.proxy_id,
                                                     share_identity=request.share_identity))


@router.websocket("/{serial}/live")
async def live_view(websocket: WebSocket, serial: str, user_id: int | None = None, access_token: str = ""):
    """Bridge the phone's screen and input. Text frames carry JSON, binary frames scrcpy video packets."""
    if not websocket_token_valid(access_token or websocket.headers.get("x-manager-token", "")):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    session = None
    try:
        # No Android user is shown or controlled while ADB runs as root; the viewer retries until it isn't.
        await run_in_threadpool(android_devices.ensure_not_rooted, serial)
        # While a queued job holds the phone, the job's own account can be watched, never switched or touched.
        while True:
            try:
                watching = user_id is not None and await run_in_threadpool(android_devices.watch_job, serial, user_id)
                if user_id is not None and not watching and not await run_in_threadpool(android_devices.show_if_on_screen, serial, user_id):
                    state = await _switch_with_progress(websocket, serial, user_id)
                    if not state["ready"]:
                        await websocket.send_json({"type": "error", "message": state["reason"]})
                        return
                break
            except android_devices.PhoneSwitching:
                # Another viewer or an opening is switching the phone: show its steps, then try again.
                await _follow_other_switch(websocket, serial)
        await websocket.send_json({"type": "status", "message": "Starting the screen stream…"})
        session = await android_live.open_session(serial)
        await websocket.send_json({"type": "meta", "device_name": session.device_name, **(session.size or {})})
        await _bridge(websocket, session)
    except android_devices.PhoneBusy as exc:
        # The viewer retries on its own until the job is done.
        await websocket.send_json({"type": "busy", "message": str(exc)})
    except (android_devices.DeviceNotFound, AdbError, android_live.LiveViewError, ValueError) as exc:
        await _send_error(websocket, str(exc))
    except WebSocketDisconnect:
        pass
    finally:
        if session:
            await android_live.close_session(session)
        try:
            await websocket.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


async def _follow_other_switch(websocket: WebSocket, serial: str) -> None:
    """Relays the steps of a switch someone else started until it ends."""
    last = None
    while True:
        step = await run_in_threadpool(android_devices.switch_step, serial)
        if step is None:
            return
        if step != last:
            last = step
            await websocket.send_json({"type": "status", "message": step})
        await asyncio.sleep(SWITCH_FOLLOW_INTERVAL_S)


async def _switch_with_progress(websocket: WebSocket, serial: str, user_id: int) -> dict:
    """Switches users in a worker thread, telling the viewer each step as the phone reaches it."""
    loop = asyncio.get_running_loop()
    steps: asyncio.Queue[str] = asyncio.Queue()
    work = asyncio.ensure_future(run_in_threadpool(
        android_devices.switch_user, serial, user_id,
        lambda message: loop.call_soon_threadsafe(steps.put_nowait, message)))
    while True:
        step = asyncio.ensure_future(steps.get())
        await asyncio.wait({work, step}, return_when=asyncio.FIRST_COMPLETED)
        if step.done():
            await websocket.send_json({"type": "status", "message": step.result()})
            continue
        step.cancel()
        return work.result()


async def _bridge(websocket: WebSocket, session: android_live.LiveSession) -> None:
    async def video():
        while True:
            await websocket.send_bytes(await session.read_packet())

    async def control():
        while True:
            try:
                message = json.loads(await websocket.receive_text())
                if message.get("type") in ("get_clipboard", "copy"):
                    if message["type"] == "copy" and _input_allowed(session.serial, {"type": "key"}):
                        # Ctrl+C on the screen: the app on the phone copies its selection first.
                        await session.send({"type": "key", "keycode": android_live.KEY_COPY})
                        await asyncio.sleep(COPY_KEY_WAIT_S)
                    await websocket.send_json(await _phone_clipboard(session, clipboard))
                elif _input_allowed(session.serial, message):
                    await session.send(message)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # Ignore malformed input instead of dropping the view.

    clipboard: dict = {}  # the last clipboard seen, so each copy on the phone reaches the PC once
    tasks = [asyncio.create_task(video()), asyncio.create_task(control()),
             asyncio.create_task(session.drain_device_messages()), asyncio.create_task(_watch_screen(websocket, session)),
             asyncio.create_task(_watch_job(websocket, session.serial)),
             asyncio.create_task(_watch_clipboard(websocket, session, clipboard))]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            error = task.exception()
            if isinstance(error, asyncio.IncompleteReadError) or (error is None and task is tasks[2]):
                await _send_error(websocket, "The phone stopped streaming. It may have been disconnected.")
            elif error and not isinstance(error, WebSocketDisconnect):
                raise error
    finally:
        for task in tasks:
            task.cancel()


async def _phone_clipboard(session: android_live.LiveSession, seen: dict | None = None) -> dict:
    """The clipboard of the Android user on the phone's screen, for copying to the PC. Only reads,
    so it works while a queued job drives the phone, but never while ADB runs as root."""
    try:
        found = await asyncio.to_thread(session.client.foreground_clipboard, session.serial)
    except (AdbError, ValueError) as exc:
        return {"type": "clipboard", "text": None, "message": str(exc) or "Couldn’t read the phone’s clipboard."}
    if found is None:
        return {"type": "clipboard", "text": None, "message": android_devices.ROOT_MESSAGE}
    if seen is not None:
        seen["last"] = found
    if not found[1]:
        return {"type": "clipboard", "text": None, "message": "The phone’s clipboard has no text. Copy some on the phone first."}
    return {"type": "clipboard", "text": found[1][:CLIPBOARD_MAX_CHARS]}


async def _watch_clipboard(websocket: WebSocket, session: android_live.LiveSession, seen: dict) -> None:
    """Sends text copied on the phone to the viewer, which puts it on the PC's clipboard.

    The clipboard found when the viewer opens, or when another user comes on screen, is only
    remembered: just a new copy on the phone replaces what is on the PC's clipboard."""
    while True:
        await asyncio.sleep(CLIPBOARD_POLL_S)
        try:
            found = await asyncio.to_thread(session.client.foreground_clipboard, session.serial)
        except (AdbError, ValueError):
            continue  # a slow or odd reply is no reason to drop the view
        last = seen.get("last")
        seen["last"] = found
        if found is None or last is None or found[0] != last[0] or not found[1] or found[1] == last[1]:
            continue
        await websocket.send_json({"type": "clipboard", "text": found[1][:CLIPBOARD_MAX_CHARS], "auto": True})


def _input_allowed(serial: str, message: dict) -> bool:
    """While a queued job drives the phone, taps and keys would break it; asking for a fresh key
    frame only touches the stream."""
    return android_devices.job_on(serial) is None or message.get("type") == "reset_video"


async def _watch_job(websocket: WebSocket, serial: str) -> None:
    """Tells the viewer when a queued job starts or stops driving the phone: input is off meanwhile."""
    view_only = False
    while True:
        busy = android_devices.job_on(serial) is not None
        if busy != view_only:
            view_only = busy
            message = await asyncio.to_thread(android_devices.view_only_message, serial) if busy else None
            await websocket.send_json({"type": "view_only", "on": busy, "message": message})
        await asyncio.sleep(JOB_WATCH_INTERVAL_S)


async def _watch_screen(websocket: WebSocket, session: android_live.LiveSession) -> None:
    """Tells the viewer when the phone's screen turns off or on, because a sleeping phone only streams black.

    A screen that sleeps just after the stream starts is woken instead, so opening the viewer needs no extra click.
    """
    awake = True
    wake_until = time.monotonic() + SCREEN_WAKE_GRACE_S
    while True:
        try:
            current = await asyncio.to_thread(session.client.screen_awake, session.serial)
            if current is False and time.monotonic() < wake_until:
                await asyncio.to_thread(session.client.wake_screen, session.serial)
                current = None  # The next reading shows whether it woke.
        except AdbError:
            current = None  # A slow adb call is no reason to drop the view; the video task notices a lost phone.
        if current is not None and current != awake:
            awake = current
            await websocket.send_json({"type": "screen", "awake": awake})
        await asyncio.sleep(SCREEN_POLL_S)


async def _send_error(websocket: WebSocket, message: str) -> None:
    try:
        await websocket.send_json({"type": "error", "message": message})
    except (RuntimeError, WebSocketDisconnect):
        pass
