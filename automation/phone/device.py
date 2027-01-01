"""One phone account's screen and input: the only phone code that talks to the phone.

Frames come from a scrcpy stream (H.264 decoded with PyAV; a still screen sends no frames, so the last
one is kept). Touches and keys go over scrcpy's control socket, text through the companion app's
clipboard in the account's own Android user, and media through the companion app's gallery writer.
Facebook is only ever operated through the screen: no intents are sent to it.
"""

from __future__ import annotations

import asyncio
import os
import random
import struct
import threading
import time
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from backend.services import android_live
from backend.services.adb_client import AdbClient, AdbError
from backend.services.android_agent import AGENT_AUTHORITY, agent_call

from phone.screen import ICON_SPREAD, Line, Point, find_template, lines_from_ocr, load_templates

FACEBOOK = "com.facebook.katana"
KEY_HOME, KEY_BACK, KEY_ESCAPE, KEY_PASTE = 3, 4, 111, 279
AGENT_TIMEOUT_S = 15.0
MEDIA_SAVE_TIMEOUT_S = 60.0
# Facebook's own login approval screen: it can open over the feed at any moment, and input must never land on it.
APPROVAL_SCREEN = "approvefromanotherdevice"
APPROVAL_WAIT_S = 15.0
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4"}


class PhoneError(RuntimeError):
    pass


class GalleryMarkersFull(PhoneError):
    """The gallery refused the file for want of its per-user marker (many Android users)."""


class ApprovalScreenUp(PhoneError):
    """Facebook's login approval screen stayed up: a person looks at it; nothing is tapped."""


def media_mime(path: str) -> str:
    mime = MIME.get(Path(path).suffix.lower())
    if not mime:
        raise PhoneError(f"Unsupported media type: {Path(path).name} (use JPEG, PNG or MP4)")
    return mime


# A judged frame older than this is not what a failure was decided on.
JUDGED_MAX_AGE_S = 120.0
# How often a read asks the phone whether its screen is still on. The screen times out in a long wait
# with no input (a slow upload), and its stream then repeats the last frame, so it cannot show this.
AWAKE_CHECK_S = 30.0
# Frames a second the job's screen stream sends (a person's live view gets 30). A job judges screens
# that have settled; a frame every 0.1 s still leaves the shortest settle wait (0.5 s) a 5x margin,
# at a third of the decoding.
JOB_MAX_FPS = 10
# Mean grey-level change (0-255, on a small copy) above which the live screen differs from it.
SCREEN_CHANGED = 2.0
# A screen under an app's dim overlay (a sheet or menu still opening, or one that hangs) has almost no
# bright pixels between the status and navigation bars: white text and backgrounds drop to grey.
DIM_BRIGHT = 200
DIM_MAX_BRIGHT_SHARE = 0.002


DEFAULT_OCR_THREADS = 4


def ocr_threads() -> int:
    """CPU threads for this job's OCR model. The backend sets AUTOMATION_OCR_THREADS from the CPU and
    the parallel-job limit (2-4, `recommended_ocr_threads`), so many phones do not fight over the CPU;
    run by hand without it, the model keeps the default."""
    try:
        threads = int(os.environ.get("AUTOMATION_OCR_THREADS", ""))
    except ValueError:
        return DEFAULT_OCR_THREADS
    return threads if threads > 0 else DEFAULT_OCR_THREADS


def is_dimmed(image: np.ndarray) -> bool:
    """The frame sits under a dim overlay: nearly no pixel below the status bar and above the navigation
    bar is bright. A normal light or dark screen has white backgrounds or white text there."""
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    height = grey.shape[0]
    content = grey[int(height * 0.08):int(height * 0.88)]
    return float((content > DIM_BRIGHT).mean()) < DIM_MAX_BRIGHT_SHARE


def screen_change(first: np.ndarray, second: np.ndarray) -> float:
    """Mean grey-level difference between two frames, on a small copy."""
    def small(image):
        grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        return cv2.resize(grey, (90, 195), interpolation=cv2.INTER_AREA).astype(np.int16)
    return float(np.abs(small(first) - small(second)).mean())


class PhoneDevice:
    """Async primitives for the flows. Points are in stream pixels (576 wide on a 1080 px phone);
    `pt` converts full-resolution coordinates."""

    def __init__(self, serial: str, user_id: int, evidence_dir: Path, log: Callable[..., None],
                 client: AdbClient | None = None, reader=None):
        self.serial, self.user_id = serial, int(user_id)
        self.evidence_dir = evidence_dir
        self.log = log
        self.client = client or AdbClient()
        self.reader = reader
        self.templates = load_templates()
        self.session = None
        self.width = self.height = 0
        self._codec = None
        self._config = b""
        self._frame: np.ndarray | None = None
        # The newest decoded frame, turned into an image only when the job looks at the screen: most
        # frames are never looked at, and converting each one cost CPU for every running phone.
        self._raw = None
        self.frame_count = 0
        # The frame the flows last judged (read or searched), when, and when input was last sent:
        # evidence shows that frame while nothing has been sent since.
        self._judged: tuple[np.ndarray, float] | None = None
        self._acted_at = 0.0
        self._lock = threading.Lock()
        self._tasks: list[asyncio.Task] = []
        self._warmed = False
        self._awake_checked = time.monotonic()
        # The last OCR result and the stream frame it was read from: a still screen sends no new frames,
        # so a wait that reads again and again reuses it instead of reading the same picture each time.
        self._read_cache: tuple[int, list[Line]] | None = None
        self.reads = self.reads_reused = 0

    # --- session ------------------------------------------------------------------------------
    async def open(self) -> None:
        import av
        if self.reader is None:
            from engine.ocr_reader import create_reader
            threads = ocr_threads()
            self.reader = await asyncio.to_thread(create_reader, requested_device="cpu", threads=threads)
            self.log(event="ocr", threads=threads)
        await asyncio.to_thread(self._wake_into_user)
        self.session = await android_live.open_session(self.serial, self.client, max_fps=JOB_MAX_FPS,
                                                     stay_awake=False)
        self.width, self.height = self.session.size["width"], self.session.size["height"]
        self._codec = av.CodecContext.create("h264", "r")
        self._tasks = [asyncio.create_task(self._pump()), asyncio.create_task(self.session.drain_device_messages())]
        for _ in range(50):  # the first frame arrives within about a second
            if self.frame_count:
                return
            await asyncio.sleep(0.1)
        raise PhoneError("The phone's screen stream sent no picture")

    async def close(self) -> None:
        if self.reads:
            self.log(event="screen_reads", reads=self.reads, reused=self.reads_reused)
        self._read_cache = None
        for task in self._tasks:
            task.cancel()
        if self.session:
            await android_live.close_session(self.session)
            self.session = None
        self._warmed = False

    def _wake_into_user(self) -> None:
        """The account's Android user on screen, awake and past a swipe lock screen."""
        if self.client.current_user(self.serial) != self.user_id:
            self.client.switch_user(self.serial, self.user_id)
            time.sleep(4)
        self._wake_screen()

    def _wake_screen(self) -> bool:
        """Screen on and past a swipe lock screen; True when it had gone off."""
        if self.client.screen_awake(self.serial):
            return False
        self.client.wake_screen(self.serial)
        time.sleep(0.8)
        if self.client.lock_screen_showing(self.serial):
            self.client.dismiss_lock_screen(self.serial)
            time.sleep(1)
            if self.client.lock_screen_showing(self.serial):
                raise PhoneError("The phone is locked with a PIN or pattern; remove the lock for this user")
        return True

    async def keep_awake(self, now: bool = False) -> None:
        """Wakes the screen when it has timed out, checked at most every AWAKE_CHECK_S, or right away with
        `now` (before the launcher is used: swipes on a dark screen open nothing). Nothing is tapped, so a
        wait such as an upload is not disturbed."""
        if not now and time.monotonic() - self._awake_checked < AWAKE_CHECK_S:
            return
        self._awake_checked = time.monotonic()
        try:
            woke = await asyncio.to_thread(self._wake_screen)
        except AdbError:
            return  # the next read asks again
        if woke:
            self.log(event="screen", state="off", action="woke")

    async def _pump(self) -> None:
        while True:
            self._feed(await self.session.read_packet())

    def _feed(self, packet: bytes) -> None:
        import av
        pts, _ = struct.unpack(">QI", packet[:12])
        if pts & (1 << 63):  # codec config: prepended to the next frame
            self._config = packet[12:]
            return
        data, self._config = self._config + packet[12:], b""
        # Every frame is decoded (each builds on the last), but none is converted here.
        for frame in self._codec.decode(av.Packet(data)):
            with self._lock:
                self._raw, self.frame_count = frame, self.frame_count + 1

    def _latest(self) -> np.ndarray | None:
        """The newest frame as an image, converted on first look (hold `_lock`)."""
        if self._raw is not None:
            self._frame, self._raw = self._raw.to_ndarray(format="bgr24"), None
        return self._frame

    # --- seeing -------------------------------------------------------------------------------
    def image(self) -> np.ndarray | None:
        with self._lock:
            image = self._latest()
            return None if image is None else image.copy()

    def _judge(self) -> np.ndarray | None:
        return self._judge_counted()[0]

    def _judge_counted(self) -> tuple[np.ndarray | None, int]:
        """The live frame, judged now, and its number in the stream (taken together)."""
        with self._lock:
            latest = self._latest()
            image = None if latest is None else latest.copy()
            count = self.frame_count
        if image is not None:
            self._judged = (image, time.monotonic())
        return image, count

    def judged_image(self) -> np.ndarray | None:
        """The frame last read or searched, while no input has been sent since; else the live one.
        Checks on a read's lines use this so their pixels come from the same moment as the text."""
        if self._judged is not None:
            image, taken = self._judged
            if taken >= self._acted_at and time.monotonic() - taken <= JUDGED_MAX_AGE_S:
                return image
        return self.image()

    async def read(self) -> list[Line]:
        """The text on screen. The same frame always reads the same, so a frame already read (the screen
        has not changed since) is not read again."""
        await self.keep_awake()
        image, count = self._judge_counted()
        if image is None:
            return []
        self.reads += 1
        cached = self._read_cache
        if cached is not None and cached[0] == count:
            self.reads_reused += 1
            return list(cached[1])
        lines = await asyncio.to_thread(lambda: lines_from_ocr(self.reader.readtext(image[:, :, ::-1])))
        self._read_cache = (count, lines)
        return list(lines)

    def find_icon(self, name: str, below: float | None = None, above: float | None = None) -> Point | None:
        image = self._judge()
        return None if image is None else find_template(image, self.templates[name], below, ICON_SPREAD.get(name, 0.06),
                                                        above=above)

    def dimmed(self) -> bool:
        """The screen is under an app's dim overlay (see `is_dimmed`)."""
        image = self._judge()
        return image is not None and is_dimmed(image)

    def snapshot(self, name: str) -> str | None:
        """Save the frame the last decision was made on. When the live screen has changed since, it
        is saved beside it as <name>_after, so evidence shows both what was judged and what followed."""
        judged = self.judged_image()
        if judged is None:
            return None
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        path = self.evidence_dir / f"{name}.png"
        cv2.imwrite(str(path), judged)
        live = self.image()
        if live is not None and live is not judged and screen_change(judged, live) > SCREEN_CHANGED:
            cv2.imwrite(str(self.evidence_dir / f"{name}_after.png"), live)
        return str(path)

    def focus(self) -> str | None:
        try:
            return self.client.focused_window(self.serial)
        except AdbError:
            return None

    def launch_facebook(self) -> str:
        """Facebook started by its launcher intent in this Android user, as its icon would start it: the
        activity Android itself resolves for the launcher, never a deep link into a screen. Returns the
        activity started. Raises PhoneError when Android names none or refuses to start it."""
        try:
            found = self.client.shell(self.serial, "cmd", "package", "resolve-activity", "--brief", "--user",
                                      str(self.user_id), "-a", "android.intent.action.MAIN",
                                      "-c", "android.intent.category.LAUNCHER", FACEBOOK, timeout=10)
            activity = next((line.strip() for line in reversed(found.splitlines())
                             if line.strip().startswith(FACEBOOK + "/")), None)
            if not activity:
                raise PhoneError(f"Android has no launcher activity for {FACEBOOK} in user {self.user_id}")
            started = self.client.shell(self.serial, "am", "start", "--user", str(self.user_id),
                                        "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
                                        "-n", activity, timeout=15)
        except AdbError as error:
            raise PhoneError(f"Facebook could not be started by its launcher intent: {error}") from error
        if "Error" in started:
            raise PhoneError(f"Facebook could not be started by its launcher intent: {started.strip()[:200]}")
        return activity

    def restart_facebook(self) -> str:
        """Facebook force-stopped in this Android user only, then started by its launcher intent (see
        launch_facebook). Its pending uploads stay on the phone and resume on the new start. Returns the
        activity started; raises PhoneError when Android refuses either step."""
        try:
            self.client.shell(self.serial, "am", "force-stop", "--user", str(self.user_id), FACEBOOK, timeout=15)
        except AdbError as error:
            raise PhoneError(f"Facebook could not be stopped: {error}") from error
        return self.launch_facebook()

    def keyboard_shown(self) -> bool:
        """The on-screen keyboard is up. A swipe over it would gesture-type words into the focused field."""
        try:
            return "mInputShown=true" in self.client.shell(self.serial, "dumpsys input_method | grep -m1 mInputShown; true")
        except AdbError:
            return True  # unknown: treat as shown, so no swipe lands on a keyboard

    def pt(self, x_full: float, y_full: float) -> Point:
        scale = self.width / 1080
        return x_full * scale, y_full * scale

    # --- time ---------------------------------------------------------------------------------
    @staticmethod
    def now() -> float:
        return time.monotonic()

    @staticmethod
    async def sleep(seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def settle(self, quiet: float = 0.6, timeout: float = 5.0) -> None:
        """Until the screen stops changing. A tap while the feed still coasts after a swipe only
        stops the scroll, so taps after a swipe wait for this."""
        deadline = time.monotonic() + timeout
        last, since = self.frame_count, time.monotonic()
        while time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            if self.frame_count != last:
                last, since = self.frame_count, time.monotonic()
            elif time.monotonic() - since >= quiet:
                return

    # --- acting -------------------------------------------------------------------------------
    def _approval_up(self) -> bool:
        return APPROVAL_SCREEN in (self.focus() or "")

    async def _clear_of_approval(self) -> None:
        """Right before any input: waits while the login approval screen has focus, keeping its frame."""
        if not await asyncio.to_thread(self._approval_up):
            return
        self.log(event="approval_screen", action="waiting, no input")
        self.snapshot(f"approval_screen_{int(time.time())}")
        deadline = time.monotonic() + APPROVAL_WAIT_S
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            if not await asyncio.to_thread(self._approval_up):
                self.log(event="approval_screen", action="closed by itself")
                return
        self.snapshot(f"approval_screen_stayed_{int(time.time())}")
        raise ApprovalScreenUp("Facebook's login approval screen stayed open; check the account on the phone")

    async def _touch(self, action: int, x: float, y: float) -> None:
        self._acted_at = time.monotonic()
        await self.session.send({"type": "touch", "action": action, "x": int(x), "y": int(y),
                                 "width": self.width, "height": self.height})

    async def tap(self, point: Point, jitter: float = 4) -> None:
        x, y = point[0] + random.uniform(-jitter, jitter), point[1] + random.uniform(-jitter, jitter)
        await asyncio.sleep(random.uniform(0.25, 0.7))
        await self._clear_of_approval()
        await self._touch(android_live.ACTION_DOWN, x, y)
        await asyncio.sleep(random.uniform(0.05, 0.12))
        await self._touch(android_live.ACTION_UP, x, y)
        await asyncio.sleep(random.uniform(0.5, 1.0))

    async def swipe(self, start: Point, end: Point, duration: float = 0.35) -> None:
        """An eased finger path with a little sideways wobble, then wait for the scroll to stop. The
        per-step sleep carries a small jitter so events aren't on a perfect clock."""
        steps = 14
        step_sleep = duration / steps
        await self._clear_of_approval()
        await self._touch(android_live.ACTION_DOWN, *start)
        for i in range(1, steps + 1):
            t = i / steps
            ease = t * t * (3 - 2 * t)
            await self._touch(android_live.ACTION_MOVE, start[0] + (end[0] - start[0]) * ease + random.uniform(-2, 2),
                              start[1] + (end[1] - start[1]) * ease)
            await asyncio.sleep(step_sleep * random.uniform(0.80, 1.20))
        await self._touch(android_live.ACTION_UP, *end)
        await self.settle()

    async def drag(self, start: Point, end: Point, hold: float = 1.0, duration: float = 1.2) -> None:
        """A long press, then the finger carried to `end` and held there before it lifts: how an app icon is
        picked up in the launcher and dropped somewhere else."""
        await self._clear_of_approval()
        await self._touch(android_live.ACTION_DOWN, *start)
        await asyncio.sleep(hold * random.uniform(0.95, 1.15))
        steps = 24
        for i in range(1, steps + 1):
            t = i / steps
            ease = t * t * (3 - 2 * t)
            await self._touch(android_live.ACTION_MOVE, start[0] + (end[0] - start[0]) * ease + random.uniform(-2, 2),
                              start[1] + (end[1] - start[1]) * ease)
            await asyncio.sleep(duration / steps * random.uniform(0.80, 1.20))
        await asyncio.sleep(random.uniform(0.7, 1.0))  # the home screen makes room under the finger
        await self._touch(android_live.ACTION_UP, *end)
        await self.settle()

    async def key(self, code: int) -> None:
        await self._clear_of_approval()
        self._acted_at = time.monotonic()
        await self.session.send({"type": "key", "keycode": code})
        await asyncio.sleep(random.uniform(0.5, 0.9))

    async def paste(self, text: str) -> None:
        """Through the companion app's clipboard in this user (scrcpy's would land in user 0), so any
        language and emoji arrive intact. The clipboard is cleared again right after."""
        await asyncio.to_thread(agent_call, self.client, self.serial, self.user_id, "set_clipboard",
                                AGENT_TIMEOUT_S, {"text": text})
        try:
            await self.key(KEY_PASTE)
        finally:
            await asyncio.to_thread(agent_call, self.client, self.serial, self.user_id, "clear_clipboard",
                                    AGENT_TIMEOUT_S)

    async def type_text(self, text: str) -> None:
        """Type text one or two characters at a time through scrcpy's inject-text, with per-chunk
        random delays, so the field fills the way a thumb would type instead of landing all at once.
        Caller handles the paste fallback if typing fails."""
        await self._clear_of_approval()
        i = 0
        while i < len(text):
            chunk_len = 1 if random.random() < 0.75 else 2
            chunk = text[i:i + chunk_len]
            # scrcpy caps inject-text at 300 bytes; one or two chars never approach that.
            self._acted_at = time.monotonic()
            await self.session.send({"type": "text", "text": chunk})
            i += len(chunk)
            # Base ~70 ms/char with jitter, plus a longer pause at word breaks and the odd think.
            delay = random.uniform(0.05, 0.11) * chunk_len
            if chunk.endswith(" ") or chunk.endswith("\n"):
                delay += random.uniform(0.10, 0.25)
            if random.random() < 0.04:
                delay += random.uniform(0.35, 0.90)
            await asyncio.sleep(delay)

    # --- media --------------------------------------------------------------------------------
    def put_media(self, path: str, name: str) -> str:
        """The companion app saves the file to this user's gallery as its own item, like
        any app saving a download. Returns the gallery item's content URI. When the phone ran out of
        gallery markers and has su (a rooted Samsung, say), the markers are turned off and the file is
        saved once more under a fresh name."""
        try:
            return self._put_media_once(path, name)
        except GalleryMarkersFull:
            from backend.services import android_files
            if not android_files.turn_gallery_markers_off(self.client, self.serial):
                raise PhoneError(android_files.MARKERS_FULL) from None
            stem, dot, ext = name.rpartition(".")
            try:
                return self._put_media_once(path, f"{stem}_2.{ext}" if dot else f"{name}_2")
            except GalleryMarkersFull:
                raise PhoneError(android_files.MARKERS_FULL) from None

    def _put_media_once(self, path: str, name: str) -> str:
        mime = media_mime(path)
        uri = f"content://{AGENT_AUTHORITY}/media?name={name}&mime={mime}"
        self.client.write_content(self.serial, self.user_id, uri, path, stop_when=lambda: self._media_failed(name))
        deadline = time.monotonic() + MEDIA_SAVE_TIMEOUT_S
        while time.monotonic() < deadline:
            status = agent_call(self.client, self.serial, self.user_id, "media_status", AGENT_TIMEOUT_S, {"name": name})
            if status.get("state") == "saved":
                return status["uri"]
            if status.get("state") == "failed":
                # On a phone with many Android users the gallery can run out of room for its per-user
                # marker: the error is then only "custom scalar function", the phone's log says why.
                if "custom scalar function" in str(status.get("error")):
                    from backend.services import android_files
                    if android_files.gallery_markers_full(android_files._read_gallery_log(self.client, self.serial)):
                        raise GalleryMarkersFull(android_files.MARKERS_FULL)
                raise PhoneError(f"The companion app could not save the media: {status.get('error')}")
            time.sleep(0.5)
        raise PhoneError("The companion app did not finish saving the media")

    def _media_failed(self, name: str) -> bool:
        """The companion app stops reading once the gallery refuses a file, so the write is cut short."""
        try:
            status = agent_call(self.client, self.serial, self.user_id, "media_status", AGENT_TIMEOUT_S, {"name": name})
        except AdbError:
            return False
        return status.get("state") == "failed"

    def delete_media(self, uri: str) -> None:
        if uri.startswith("content://media/"):
            self.client.shell(self.serial, "content", "delete", "--user", str(self.user_id), "--uri", uri)
        else:
            agent_call(self.client, self.serial, self.user_id, "delete_media", AGENT_TIMEOUT_S, {"uri": uri})
