"""Facebook flows on a phone, done the way a person would: launcher icon, feed, Gallery, profile picture.

Every step reads the screen with OCR and taps what it sees. Facebook is opened by its icon; only when that
cannot reach the feed is it started once by its launcher intent (the same start the icon makes), and it is
never steered by an intent into a screen. A step that does not reach its screen fails the job with a report. Nothing after
the publish tap is ever retried: an unconfirmed publish is uncertain, not failed. The one exception is
Facebook's own "Try again" on a reel it says it stopped uploading, which re-sends the same pending reel.
"""

from __future__ import annotations

import asyncio
import random
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from phone import screen
from phone.device import KEY_BACK, KEY_ESCAPE, KEY_HOME, PhoneError
from phone.screen import Line, Point, match, texts

# A URL or long digit run that nobody types on a phone; paste is used so the caption lands verbatim.
_PASTE_PATTERNS = (
    re.compile(r"https?://|www\.", re.IGNORECASE),
    re.compile(r"\b\w+\.(com|net|org|co|io|me|app|dev|xyz|info|biz)\b", re.IGNORECASE),
    re.compile(r"\d{6,}"),
)


def _should_paste(text: str) -> bool:
    """True when the text is something a real person pastes rather than types on a phone: URLs,
    long number runs, or multi-line captions. For other text, length and content weight the choice."""
    if "\n" in text:
        return True
    if any(pattern.search(text) for pattern in _PASTE_PATTERNS):
        return True
    if len(text) <= 30:
        return False
    if len(text) > 150:
        return random.random() < 0.70
    return random.random() < 0.20

FEED_PROMPT = "What's on your mind?"
# The prompt's start alone: a floating button over the box can split OCR's read in two (profile_580, December
# 2026: "What's on your" and "d?" under Facebook's round Home button, so the feed was never recognised).
FEED_PROMPT_START = "What's on your"
# A Page's composer once a photo is picked; it shows POST right there, with no Next.
PHOTO_PROMPT = "Say something about this photo"
# The same composer for a video that is not 9:16: it would post as a plain video, not a reel, so
# such a video goes through the profile's Create reel button instead.
VIDEO_PROMPT = "Say something about this video"
# Seconds before each of the three looks for a new post on the profile; a reel can take a while.
COMMENT_WAITS = (30, 25, 25)
# A reel can take minutes after its upload bar goes before Facebook shows it on the profile.
REEL_COMMENT_WAITS = (30, 60, 120, 120)
# A "New reel" composer can spin for a while before its caption field draws (a long or large video).
REEL_COMPOSER_LOAD_S = 60
# How long Facebook's "Processing" dialog after the reel editor's Next may stay up. Slow phones took over two
# minutes (profile_402, December 2026); Next is never tapped again meanwhile. Past this the dialog is frozen:
# it stayed up for the whole 240 s on three phones (late December 2026), Back could not close it, and the
# same reel went from Next to published in 50 s on the retry. Facebook is then restarted.
REEL_PROCESSING_S = 180
# Times a reel is made again after Facebook was restarted over a frozen Processing dialog. Nothing was posted
# before it (the caption and Share come after), so making it again cannot post twice.
REEL_PROCESSING_RETRIES = 1


def _reel_composer_shown(lines: list[Line]) -> bool:
    """A reel composer with its empty caption field: the step after the editor, or in place of it."""
    return any(match(lines, prompt) for prompt in REEL_CAPTION_PROMPTS)


def feed_prompt(lines: list[Line]) -> Point | None:
    """The feed's "What's on your mind?" box, also when OCR read only its start."""
    return match(lines, FEED_PROMPT) or match(lines, FEED_PROMPT_START)


def stories_feed(lines: list[Line]) -> bool:
    """A Page's feed drawn with no "facebook" logo: the composer prompt above "Stories" and "Reels" tabs. Facebook
    opens on it after a fresh start (Charlene Pamela, December 2026). The empty composer a Page returns to after
    sharing shows the prompt too, but under "Create post" and with no such tabs."""
    return bool(feed_prompt(lines) and match(lines, "Stories", exact=True) and match(lines, "Reels", exact=True)
                and not match(lines, "Create post"))


def _reel_processing(lines: list[Line]) -> bool:
    """Facebook's "Processing" dialog over the reel editor, after its Next."""
    return bool(match(lines, "Processing", whole=True))


# The composer's titles. "Reel settings" is the same step on other accounts, and also opens with a spinner
# and a grey Share now before its caption field draws (profile_440, December 2026: the job stopped there).
REEL_COMPOSER_TITLES = ("New reel", "Reel settings")


def _reel_composer_loading(lines: list[Line]) -> bool:
    """A reel composer still loading its video: a spinner where the caption field will be, and a greyed-out
    Share now that must not be taken for an editor button that would post."""
    return (any(match(lines, title, whole=True) for title in REEL_COMPOSER_TITLES) and not _reel_composer_shown(lines)
            and not screen.reel_editor_shown(lines))


# The bar over a picker with access to selected media only ("You've allowed access to select media. You can
# add more", "Manage", "or allow access to all photos & videos."): the grid is open, nothing is asked.
_SELECTED_MEDIA_BAR = ("allowedaccess", "allphotos", "addmore")


def asks_camera_roll(lines: list[Line]) -> bool:
    """Facebook's camera roll consent is up, in place of the picker's grid. The selected-media bar's
    "allow access to all photos" offer is not that consent."""
    asking = [line for line in lines if not any(part in screen.squash(line.text) for part in _SELECTED_MEDIA_BAR)]
    return bool(match(asking, "Allow access") or match(asking, "Allow Facebook to access"))


def comment_waits(kind: str) -> tuple[float, ...]:
    """Seconds before each look for the post: the first from the publish, the rest from the look before."""
    return REEL_COMMENT_WAITS if kind == "reel" else COMMENT_WAITS


def comment_looks(kind: str, published_ago: float) -> tuple[float, ...]:
    """The looks still ahead for a comment job that starts `published_ago` s after the publish.
    Looks already missed become one look now; the later ones keep their times."""
    times, total = [], 0.0
    for wait in comment_waits(kind):
        total += wait
        times.append(total)
    ahead = [t for t in times if t > published_ago]
    if len(ahead) < len(times):
        ahead.insert(0, published_ago)
    return tuple(b - a for a, b in zip([0.0, *ahead], ahead))
PUBLISH_CONFIRM_TIMEOUT_S = 180
# How long a greyed-out publish button may stay grey before the job fails without tapping it.
PUBLISH_ENABLE_TIMEOUT_S = 180
PUBLISH_ENABLE_SCROLLS = 3  # swipes down a settings list whose end must be seen before its button turns blue
# A big video on a slow proxy may keep "Posting" up for long; leaving kills the upload.
UPLOAD_TIMEOUT_S = 900
# A photo's upload is short: once its bar has shown this long after the tap, the job stops as uncertain.
PHOTO_UPLOAD_TIMEOUT_S = 180
# The bar can vanish for a moment or be misread, so it must stay gone this long.
UPLOAD_GONE_S = 20
# A photo whose bar showed and then stayed gone this long counts as published, even when the feed never
# shows it: Facebook often returns to a feed that does not put the new post on top.
PHOTO_GONE_S = 30
# How long a reel waits on its result screen when the bar was never seen.
UPLOAD_NEVER_SEEN_S = 60
# While the bar stays, a line this often tells the manager the runner is alive, not stuck.
UPLOAD_PROGRESS_S = 60
# Times Facebook's own "Try again" is tapped after "Upload error. See details". It re-sends the same pending reel
# (Facebook's, never a new post); a second error stays uncertain.
UPLOAD_RETRIES = 1
# The buttons of the sheet that "See details" opens which re-send the reel. Nothing else on it is ever tapped.
UPLOAD_RETRY_BUTTONS = ["Try again", "Retry", "Retry upload", "Try uploading again"]
# A reel's upload bar still up this long counts as stalled. Of 1,164 phone reels confirmed by their bar in
# December 2026 none took longer than 226 s (99 % under 100 s), yet some sat at 0 % for the whole 900 s and
# then went up within seconds once Facebook was started again (Tonia Angela, Charlene Pamela, December 2026).
UPLOAD_STALL_S = 240
# Times Facebook is force-stopped and started again over a stalled upload. Facebook keeps the pending reel
# and sends it on its next start; nothing is tapped, so no new post can come of it.
UPLOAD_RESTARTS = 1
# Older reels stuck with an upload error that are discarded before a job posts.
STUCK_UPLOAD_CLEARS = 3
UPLOAD_DETAILS_WAIT_S = 10  # for that sheet after the tap on the bar
CAPTION_TRIES = 2  # pastes into a caption field that stays empty: one more after a paste that went nowhere
KEYBOARD_WAIT_S = 3.0  # for the keyboard after a tap on a text field, before typing or pasting
# A reel composer's empty caption field. "Add a caption..." is the "New reel" screen that Facebook may open
# straight from the picker, with no editor (and so no Next) before it.
REEL_CAPTION_PROMPTS = ["Describe your reel", "Add a description", "Add a caption"]
CAPTION_PROMPTS = [FEED_PROMPT, PHOTO_PROMPT, *REEL_CAPTION_PROMPTS]  # an empty caption field
# Screens past the post composer's caption, reached by its Next: backed out of before the caption is written.
PAST_CAPTION_SCREENS = ("Post settings", "Post audience")
SKIPPED_CAPTION_BACKS = 1  # Back presses from such a screen to the composer before the step fails
# The Gallery picker, with its Next that leads to the composer (not past it).
PICKER_MARKS = ("Gallery", "Select multiple")
CAPTION_ROW_PX = 20  # 1080-wide px: pieces of a caption hint OCR split in two are this close up or down


def _picker_shown(lines: list[Line]) -> bool:
    return any(match(lines, mark, exact=True) for mark in PICKER_MARKS)


# The comment box's placeholder: "Write a comment..." on posts, "Add a comment" in the reel player, and
# "Comment as NAME" under the "Get the ball rolling" sheet of a post with no comments yet.
COMMENT_BOX = ["Write a comment", "Add a comment", "Comment as"]
# Swipes down the profile looking for its tabs; promo cards can push them about three swipes below the top.
PROFILE_TAB_SCROLLS = 6
NEW_POST_MAX_MINUTES = 10  # a post whose time label is at most this old counts as this job's
PROFILE_BACK_UP_SCROLLS = 2  # swipes back up before an older post ends a look: the profile may open past our post
# Home taps that jump the feed to its top. A tap can stop short while the feed still coasts, so it gets one more.
HOME_TAPS = 2
LAUNCHES = 2  # reopenings of Facebook by its icon while returning to its feed
LAUNCH_WAIT_S = 8  # seconds the launcher may stay in front after a tap on the icon before it is tapped again
DRAWER_OPENS = 3  # swipes up that open the app drawer before the launch step fails
ICON_ABOVE_LABEL = 110  # 1080-wide px: a launcher icon sits this far above its label
# Where setup drops Facebook's icon on the home screen (1080-wide px), in order: the top rows, which a new
# Android user leaves empty under the date. A spot with any text near it (an app's label) is skipped, so the
# icon never lands on another app, which would make a folder.
HOME_DROP_SPOTS = ((810, 750), (270, 750), (810, 1000), (270, 1000))
HOME_DROP_CLEAR = (270, 300)  # 1080-wide px: no text this close (across, down) to a drop spot
PLUS_LOOKS = 2  # looks for the feed's + button, the second after the screen settles
CREATE_BAR_BOTTOM = 300  # 1080-wide px: the feed's top bar, where its + sits, ends above this
# Taps on the gallery's newest cell. One that lands while the grid still loads opens nothing (seen on a Pixel).
PICKER_TAPS = 3
GRID_CELL_PX = 360  # 1080-wide px: one cell of the three-across gallery grid
CONSENT_TAPS = 2  # taps on Facebook's "Allow access" (camera roll) before the step gives up
# Facebook hides its tab bar (Home included) while the feed is scrolled down. A slow drag up does not bring it
# back; a short quick flick up does (seen on a Pixel 7 Pro), without moving the feed much.
TAB_BAR_FLICK_S = 0.18
TAB_BAR_REVEALS = 2
# Facebook's newer layout opens on a full-screen video tab, with the tab bar at the bottom and the posts feed
# (and its "What's on your mind?") on the second tab, a newspaper icon. That tab stands in for Home there.
FEED_TABS = ("home_tab", "feed_tab")
# Reads of the composer's position before the profile picture beside it is tapped: two reads in a row must
# agree, so a feed still moving after Home cannot carry the stories row (Create story, Create reel) under the tap.
PROFILE_TAP_READS = 4
PROFILE_TAP_STILL_PX = 20  # 1080-wide px the composer may move between two reads and still count as still
# Taps before a tap that keeps opening Create story or Create reel fails the step. The feed can jump on its
# own right before a tap (seen on a Pixel 7 Pro: a refresh lands and the top bar folds away), so misses happen.
PROFILE_TAP_TRIES = 3
# What a missed profile tap opens: the stories row's cards right under the profile picture.
CREATE_SCREENS = ["Create story", "Create reel"]
# Swipes up to the top of the profile (its "followers" line) before a look scans down the posts.
PROFILE_TOP_SCROLLS = 6
# A slow drag down the posts list. A quick 0.35 s swipe flings the list on well past the drag, which
# can carry this job's post header (its time label) under the profile's sticky tab bar unread.
PROFILE_SCAN_SWIPE_S = 1.2
# A back-up drag that moves the older post's time label less than this (1080-wide px) did not scroll.
PROFILE_MOVED_MIN = 40
# Seconds spent reading between scrolls of a warming session.
# Forward swipes in a row that leave the screen as it was: the page has no more posts below.
PAGE_END_SWIPES = 2
READING_PAUSES = {"quick": (1.0, 3.0), "balanced": (2.5, 5.5), "relaxed": (5.0, 10.0)}


class StepFailed(Exception):
    """A step did not reach the screen it expects. Before the publish tap a job can be retried."""


class NotAReel(StepFailed):
    """Facebook opened a plain video post for the picked video."""


class AccountBlocked(Exception):
    """Logged out or stopped by Facebook: the account needs review. `kind` is "identity_verification_required" when
    Facebook asks it to confirm its identity, so the account is marked for that and not as logged out."""

    def __init__(self, message: str = "", kind: str | None = None):
        super().__init__(message)
        self.kind = kind


IDENTITY_VERIFICATION = "identity_verification_required"  # as ACCOUNT_BLOCK_ERRORS names it
LOGGED_OUT = "logged_out"


def logged_out_message(lines: list[Line]) -> str:
    """What a person reads when Facebook is logged out: the screen's own words, so it is never taken for a
    screen the steps did not know."""
    return f"Facebook is logged out on this phone; it shows {texts(lines, 8)}. Log this account in again on the phone."


def blocked_fields(blocked: AccountBlocked) -> dict:
    """What a result says about a stopped account."""
    kind = getattr(blocked, "kind", None)
    return {"account_blocked": True, **({"account_block": kind} if kind else {})}


class ProcessingStuck(StepFailed):
    """Facebook's "Processing" dialog after the reel editor's Next never closed, and Facebook was restarted
    over it. Nothing was posted: the reel may be made again from the feed."""


class UploadRetried(Exception):
    """Facebook's "Try again" was tapped during the profile looks: the new upload is watched, then the looks
    start over from that tap."""


class PublishUncertain(Exception):
    """The publish tap happened but the post was not confirmed. Never published again automatically."""


class CommentUncertain(Exception):
    """The send arrow was tapped but the comment did not show. Never sent again automatically."""


def home_drop_spot(lines: list[Line], pt: Callable[[float, float], Point]) -> Point | None:
    """The first of HOME_DROP_SPOTS with no text near it on the home screen, in stream pixels; None when all
    are taken. A widget without text may still cover it: the launcher then puts the icon in the nearest free cell."""
    clear_x, clear_y = pt(*HOME_DROP_CLEAR)
    for x, y in HOME_DROP_SPOTS:
        spot = pt(x, y)
        if not any(abs(line.point[0] - spot[0]) < clear_x and abs(line.point[1] - spot[1]) < clear_y for line in lines):
            return spot
    return None


@dataclass
class PostItem:
    kind: str  # "photo" or "reel"
    caption: str
    comment: str = ""
    caption_key: str = field(init=False)

    def __post_init__(self):
        if self.kind not in ("photo", "reel"):
            raise ValueError("kind must be photo or reel")
        self.caption_key = screen.caption_key(self.caption)


class Flows:
    def __init__(self, device, log: Callable[..., None]):
        self.device = device
        self.log = log
        # Set by wait_published: the reel's upload bar was seen, then stayed gone.
        self.upload_seen = False
        # Facebook's "Upload error. Retrying..." bar once seen after the publish tap, else None.
        self.upload_retry_bar: str | None = None
        # When the reel's current upload began: the publish tap, or the last tap on Facebook's "Try again".
        self.upload_from = 0.0
        self.upload_retries = 0  # taps on Facebook's "Try again" for this reel
        self.upload_restarts = 0  # Facebook force-stopped and started again over this reel's stalled upload
        # An upload recheck sends nothing: it never taps Facebook's Try again, and watches a shorter while.
        self.allow_upload_retry = True
        self.max_upload_restarts = UPLOAD_RESTARTS  # 0 for a recheck, which restarted Facebook itself
        self.upload_error_seen = False  # Facebook showed an "Upload error" bar for this reel
        self.reel_upload_limit = UPLOAD_TIMEOUT_S
        # The upload bar was still up when the watch gave up: Facebook may still send the reel later.
        self.upload_pending = False
        # Upload error bars that are not this reel's: an older reel Facebook would not discard, or one shown
        # beside this reel's own Uploading bar. Only a further error bar is this reel's.
        self.others_upload_errors = 0
        self.feed_lines: list[Line] = []  # the feed as discard_until_feed last reached it

    # --- waiting ------------------------------------------------------------------------------
    async def wait_for(self, step: str, any_of: list[str], timeout: float = 20.0, exact: bool = False,
                       handle_interruptions: bool = True, evidence: bool = True,
                       discard_old: bool = False, whole: tuple[str, ...] = (),
                       icons: tuple[str, ...] = (), rows: bool = False) -> tuple[str, Point, list[Line]]:
        """Until one of the texts (or else one of the `icons` templates, returned by name) shows; known
        pop-ups are closed meanwhile. A caller that recovers from a
        miss passes `evidence=False`, so only real failures leave a fail_ screenshot. `discard_old` is for a
        step before this job has made anything: a prompt about an earlier job's post is answered with discard.
        The texts in `whole` must fill their line (see `match`). With `rows`, a text may also be split
        across pieces of one row (see `screen.joined_rows`), as OCR splits a caption field's hint."""
        dev = self.device
        deadline = dev.now() + timeout
        lines: list[Line] = []
        while dev.now() < deadline:
            lines = await dev.read()
            old_post = screen.discard_button(lines) if discard_old else None
            if old_post:
                self.log(event="leftover", screen=step, action="discard")
                await dev.tap(old_post)
                await dev.settle(timeout=2.0)
                continue
            seen = lines + self._joined_rows(lines) if rows else lines
            for wanted in any_of:
                point = match(seen, wanted, exact, whole=wanted in whole)
                if point:
                    return wanted, point, lines
            for icon in icons:
                point = dev.find_icon(icon)
                if point:
                    return icon, point, lines
            self.check_account(lines)
            if handle_interruptions and await self.close_interruption(lines):
                continue
            await dev.sleep(0.6)
        if evidence:
            dev.snapshot(f"fail_{step.replace(' ', '_')}_{int(time.time())}")
        raise StepFailed(f"{step}: none of {any_of} appeared; screen shows {texts(lines)}")

    def _joined_rows(self, lines: list[Line]) -> list[Line]:
        return screen.joined_rows(lines, self.device.pt(0, CAPTION_ROW_PX)[1])

    def _caption_prompt(self, lines: list[Line]) -> Point | None:
        """An empty caption field's hint, also when OCR split it in two on its row."""
        seen = lines + self._joined_rows(lines)
        return next((point for point in (match(seen, prompt) for prompt in CAPTION_PROMPTS) if point), None)

    def check_account(self, lines: list[Line]) -> None:
        if screen.logged_out(lines):
            self.device.snapshot(f"logged_out_{int(time.time())}")
            raise AccountBlocked(logged_out_message(lines), kind=LOGGED_OUT)
        if screen.identity_check(lines):
            self.device.snapshot(f"checkpoint_{int(time.time())}")
            raise AccountBlocked(f"Facebook asks to confirm this account's identity: {texts(lines, 6)}",
                                 kind=IDENTITY_VERIFICATION)
        if screen.checkpoint(lines):
            self.device.snapshot(f"checkpoint_{int(time.time())}")
            raise AccountBlocked(f"Facebook stopped the account: {texts(lines, 6)}")

    async def close_interruption(self, lines: list[Line]) -> bool:
        found = screen.interruption(lines)
        if not found:
            return False
        kind, action, point = found
        # A checkpoint can offer Not now too; it is never dismissed as a pop-up (Caroline Thompson, December 2026:
        # "Confirm identity" was closed twice while her reel uploaded). It stops the job and holds the account.
        self.check_account(lines)
        # The launcher's own widgets are no pop-up: the weather widget's "Location unavailable… turn on location"
        # passed for a location prompt, and Back on the home screen, eight times over, kept Facebook from being
        # opened again (Erika Marguerite, Ella Jones, December 2026). A real dialog has its own window in front.
        if "launcher" in (await asyncio.to_thread(self.device.focus) or "").casefold():
            return False
        self.log(event="interruption", kind=kind, context=texts(lines, 4))
        if action == "tap":
            await self.device.tap(point)
        else:
            await self.device.key(KEY_BACK)
        return True

    async def _wait_for_keyboard(self) -> bool:
        """Until the keyboard shows (the tapped field has focus), at most KEYBOARD_WAIT_S. False when it
        never did: the text is still entered, as some fields open their own screen first."""
        dev = self.device
        deadline = dev.now() + KEYBOARD_WAIT_S
        while True:
            if await asyncio.to_thread(dev.keyboard_shown):
                return True
            if dev.now() >= deadline:
                self.log(event="keyboard", action="not shown after the tap")
                return False
            await dev.sleep(0.3)

    async def scroll(self, start: Point, end: Point, duration: float = 0.35) -> None:
        """A swipe that never lands on the keyboard: with the keyboard up (a comment box focused) it
        would gesture-type words into the box. The keyboard is hidden and its sheet closed first."""
        dev = self.device
        if await asyncio.to_thread(dev.keyboard_shown):
            self.log(event="keyboard", action="hide and close before scrolling")
            await dev.key(KEY_ESCAPE)
            if await asyncio.to_thread(dev.keyboard_shown):
                raise StepFailed("keyboard: still shown after Escape; not scrolling over it")
            await dev.key(KEY_BACK)
        await dev.swipe(start, end, duration=duration)

    # --- warming ------------------------------------------------------------------------------
    async def warm(self, scrolls: int = 3) -> None:
        """A short browse before the session's first post: varied swipes with the occasional backtrack
        and, once in a while, a post opened by its text. No-op after the first call until the device's
        session closes. Failures are swallowed: warming is comfort, never fatal."""
        dev = self.device
        if dev._warmed or scrolls <= 0:
            return
        dev._warmed = True
        reverse_at = random.randint(4, 6)
        tap_after = random.randint(2, 3)
        forward_count = 0
        try:
            for i in range(scrolls):
                dwell = random.uniform(4.0, 8.0) if random.random() < 0.15 else random.uniform(0.8, 2.5)
                await dev.sleep(dwell)
                if forward_count >= tap_after and random.random() < 0.5:
                    lines = await dev.read()
                    readable = screen.readable_lines(lines, dev.height)
                    if readable:
                        await self._read_post(random.choice(readable), dev.sleep)
                        tap_after = forward_count + random.randint(3, 5)
                        continue
                back = i > 0 and i % reverse_at == 0
                if back:
                    reverse_at = i + random.randint(4, 6)
                else:
                    forward_count += 1
                start, end, duration = self._feed_swipe(back)
                await dev.swipe(start, end, duration=duration)
        except (StepFailed, Exception) as warm_error:  # don't let warming fail the job
            self.log(event="warm_skipped", reason=str(warm_error)[:200])

    def _feed_swipe(self, back: bool = False) -> tuple[Point, Point, float]:
        """A varied swipe: finger up moves the feed forward, finger down a little way back."""
        dev = self.device
        x = dev.width * random.uniform(0.20, 0.80)
        span = dev.height * random.uniform(0.40, 0.75)
        if back:
            start_y = dev.height * random.uniform(0.25, 0.40)
            end_y = min(dev.height * 0.95, start_y + span * 0.5)
        else:
            start_y = dev.height * random.uniform(0.70, 0.85)
            end_y = max(dev.height * 0.05, start_y - span)
        return (x, start_y), (x, end_y), random.uniform(0.25, 0.55)

    async def visit(self, options: dict, should_stop: Callable[[], bool] = lambda: False) -> dict:
        """A standalone warming session from the feed: read-only browsing of the feed and the account's
        own Page until the time is up or `should_stop` says so. Nothing is liked, commented or typed."""
        dev = self.device
        begun = dev.now()
        requested = options["surface"] if options["surface"] != "random" else random.choice(("news_feed", "profile"))
        own_page_seconds = options["max_seconds"] if requested == "profile" else 0.0
        if requested == "news_feed" and options["auto"] and random.random() < 0.6:
            own_page_seconds = options["max_seconds"] * random.uniform(0.2, 0.4)
        browsing = {"pace": options["pace"], "reread": options["reread"],
                    "long_breaks": options["long_breaks"], "should_stop": should_stop}
        scrolls, fallback, snapshot = 0, False, None
        if requested == "news_feed":
            scrolls += await self.browse(options["max_seconds"] - own_page_seconds, **browsing)
        if own_page_seconds and not should_stop():
            try:
                await self.discard_until_feed()
                await self.open_profile()
                snapshot = await self.read_page_header()
                self.log(event="warm", action="own page")
                started = dev.now()
                scrolls += await self.browse(own_page_seconds, read_posts=False, until_end=True, **browsing)
                left = own_page_seconds - (dev.now() - started)
                if left > 5 and not should_stop():  # the profile ran out of posts first: the rest on the feed
                    self.log(event="warm", action="end of own page; back to the feed")
                    await self.discard_until_feed()
                    scrolls += await self.browse(left, **browsing)
            except StepFailed as unavailable:
                self.log(event="warm", action="own page unavailable", reason=str(unavailable)[:200])
                fallback = True
                await self.discard_until_feed()
                if requested == "profile":
                    scrolls += await self.browse(own_page_seconds, **browsing)
        result = {"warming_surface_requested": requested,
                  "warming_surface": "news_feed" if fallback else requested,
                  "warming_surface_fallback": fallback, "scroll_actions": scrolls,
                  "duration_seconds": round(dev.now() - begun, 1),
                  "stop_reason": "asked_to_stop" if should_stop() else "finished"}
        if snapshot:
            result["account_snapshot"] = snapshot
        return result

    async def read_page_header(self) -> dict | None:
        """The Page's name and follower count, read at the top of its profile; None for a personal
        profile or when the header was not readable. Never fails the visit: a reading is optional."""
        try:
            await self.profile_to_top()
            await self.device.settle(timeout=2.0)
            snapshot = screen.page_header(await self.device.read(), self.device.width)
        except Exception as error:  # an optional reading never fails a visit
            self.log(event="page_header", found=False, reason=str(error)[:200])
            return None
        self.log(event="page_header", found=bool(snapshot), name=(snapshot or {}).get("name"),
                 followers=(snapshot or {}).get("followers"))
        return snapshot

    async def browse(self, seconds: float, *, pace: str = "balanced", reread: bool = False, long_breaks: bool = False,
                     read_posts: bool = True, until_end: bool = False,
                     should_stop: Callable[[], bool] = lambda: False) -> int:
        """Scrolls with reading pauses and, now and then, opens a post by its text. Every pass reads
        the screen, so a logged-out or stopped account ends the session. Returns the scrolls made.
        `until_end` (a profile, whose posts run out) also ends it once forward swipes stop moving the
        screen, instead of swiping on at the last post."""
        dev = self.device
        until = dev.now() + seconds
        scrolls, reopened = 0, False
        swiped_from: list[Line] | None = None  # the screen before the last forward swipe
        stuck = 0
        read_at = random.randint(3, 6)

        async def pause(wanted: float) -> None:
            end = min(dev.now() + wanted, until)
            while dev.now() < end and not should_stop():
                await dev.sleep(min(2.0, end - dev.now()))

        while dev.now() < until and not should_stop():
            lines = await dev.read()
            self.check_account(lines)
            if await self.close_interruption(lines):
                swiped_from = None
                continue
            if until_end and swiped_from is not None:
                stuck = stuck + 1 if screen.same_screen(swiped_from, lines) else 0
                swiped_from = None
                if stuck >= PAGE_END_SWIPES:
                    self.log(event="warm", action="end of page", scrolls=scrolls)
                    break
            focus = await asyncio.to_thread(dev.focus)
            if focus and "com.facebook" not in focus:
                if reopened:
                    raise StepFailed(f"browse: left Facebook again; {focus} is showing")
                self.log(event="warm", action="back to Facebook", focus=focus)
                reopened = True
                await self.open_feed()
                continue
            if read_posts and scrolls >= read_at:
                read_at = scrolls + random.randint(4, 8)
                readable = screen.readable_lines(lines, dev.height)
                if readable:
                    await self._read_post(random.choice(readable), pause)
                    continue
            back = reread and scrolls > 0 and random.random() < 0.15
            start, end, duration = self._feed_swipe(back)
            await self.scroll(start, end, duration)
            scrolls += 1
            if not back:
                swiped_from = lines
            self.log(event="warm", action="scroll back" if back else "scroll", scrolls=scrolls)
            await pause(random.uniform(*READING_PAUSES[pace]))
            if long_breaks and random.random() < 0.08:
                self.log(event="warm", action="long pause")
                await pause(random.uniform(8.0, 15.0))
        return scrolls

    async def _read_post(self, line: Line, pause) -> None:
        """Taps a post's text, reads, and comes back only if something actually opened: Back on the
        feed itself would leave Facebook. A long caption just expands in place; a post with media can
        open Facebook's full-screen viewer, which has no comment box but is its own window."""
        dev = self.device
        before = await asyncio.to_thread(dev.focus)
        self.log(event="warm", action="read post")
        await dev.tap(line.point)
        await pause(random.uniform(4.0, 10.0))
        lines = await dev.read()
        if await asyncio.to_thread(dev.focus) != before or any(match(lines, box) for box in COMMENT_BOX):
            await dev.key(KEY_BACK)
            await dev.sleep(random.uniform(0.8, 1.5))
            self.log(event="warm", action="closed post", focus=await asyncio.to_thread(dev.focus))

    # --- feed ---------------------------------------------------------------------------------
    async def open_feed(self) -> None:
        """Facebook on its feed, scrolled to the top, with nothing half-made left open. When its icon cannot get
        there (no icon found, Facebook closing, a screen the steps do not know), Facebook is started once by its
        launcher intent and the feed is looked for again. A stopped account is never retried this way."""
        try:
            await self._launch_facebook()
            await self.discard_until_feed()
        except StepFailed as by_icon:
            self.log(event="launch", place="launcher intent", reason=str(by_icon)[:200])
            try:
                activity = await asyncio.to_thread(self.device.launch_facebook)
            except PhoneError as refused:
                raise StepFailed(f"{by_icon}; the launcher intent failed too: {refused}") from by_icon
            self.log(event="launch", place="launcher intent", activity=activity)
            await self.device.settle(quiet=1.0, timeout=LAUNCH_WAIT_S)
            await self.discard_until_feed()

    async def _home_screen(self) -> list[Line]:
        """The phone awake on its home screen, with no sheet over it (Android's contact sharing): its lines.
        Home twice also closes an open app drawer."""
        dev = self.device
        await dev.keep_awake(now=True)
        await dev.key(KEY_HOME)
        await dev.key(KEY_HOME)
        lines = await dev.read()
        if await self.close_interruption(lines):
            await dev.key(KEY_HOME)
            lines = await dev.read()
        return lines

    def _icon(self, label: Point) -> Point:
        return label[0], label[1] - self.device.pt(0, ICON_ABOVE_LABEL)[1]

    async def _launch_facebook(self) -> None:
        """Facebook opened by its icon: on the home screen, where setup puts it, else in the app drawer."""
        label = match(await self._home_screen(), "Facebook", exact=True)
        if label:
            self.log(event="launch", place="home screen")
        else:
            label = await self._drawer_label()
            self.log(event="launch", place="app drawer")
        await self.device.tap(self._icon(label))

    async def _drawer_label(self) -> Point:
        """The app drawer opened from the home screen, and the Facebook label in it. A swipe that did not
        open it is made again from a fresh home screen: never a swipe down, which on the home screen pulls
        open the notification shade and Quick Settings instead."""
        dev = self.device
        for attempt in range(DRAWER_OPENS):
            if attempt:
                await dev.key(KEY_HOME)
                await dev.key(KEY_HOME)
            await dev.swipe(dev.pt(540, 1900), dev.pt(540, 600))
            lines = await dev.read()
            label = match(lines, "Facebook", exact=True)
            if label:
                return label
            self.log(event="retry", step="app drawer", attempt=attempt + 1, screen=texts(lines, 8))
            await self.close_interruption(lines)  # a sheet that took the swipe (Android's contact sharing)
        dev.snapshot(f"fail_drawer_{int(time.time())}")
        raise StepFailed("app drawer: the Facebook icon was not found")

    async def pin_to_home_screen(self) -> bool:
        """Setup: Facebook's icon dragged from the app drawer onto an empty spot of the home screen, so jobs open
        Facebook with one tap and no drawer swipe. False when it could not be done; jobs then use the drawer."""
        dev = self.device
        home = await self._home_screen()
        if match(home, "Facebook", exact=True):
            self.log(event="home icon", result="already there")
            return True
        spot = home_drop_spot(home, dev.pt)
        if not spot:
            self.log(event="home icon", result="skipped", reason="no empty spot", screen=texts(home, 12))
            return False
        try:
            label = await self._drawer_label()
        except StepFailed as missing:
            self.log(event="home icon", result="failed", reason=str(missing))
            return False
        self.log(event="home icon", action="drag", to=[round(v) for v in spot])
        await dev.drag(self._icon(label), spot)
        # Home twice: an app drawer still open (the drag never started) must not pass for the home screen.
        home = await self._home_screen()
        if match(home, "Facebook", exact=True) and "launcher" in (await asyncio.to_thread(dev.focus) or "").casefold():
            self.log(event="home icon", result="added")
            return True
        dev.snapshot(f"fail_home_icon_{int(time.time())}")
        self.log(event="home icon", result="failed", reason="not on the home screen after the drag", screen=texts(home, 12))
        return False

    async def _relaunch_if_left(self, launches: int) -> bool:
        """When the phone's launcher (home screen or app drawer) is in front instead of Facebook, Facebook
        is opened by its icon again; Back there does nothing. The drawer's own "Facebook" label must
        not pass for a Facebook screen either. False when Facebook is in front, or after LAUNCHES tries."""
        dev = self.device
        focus = await asyncio.to_thread(dev.focus) or ""
        if launches >= LAUNCHES or "launcher" not in focus.casefold():
            return False
        # The icon's own "Facebook" label passes the feed wait at once, so a cold start (the first open on a
        # freshly started Android user) looked like Facebook had closed: both reopenings went within seconds
        # and the run failed on the home screen (Charles Julian, December 2026). Give it time to come up first.
        for _ in range(LAUNCH_WAIT_S):
            await dev.sleep(1)
            if "launcher" not in (await asyncio.to_thread(dev.focus) or "").casefold():
                self.log(event="feed", note="Facebook came up after a slow start")
                return True
        self.log(event="feed", action="reopen facebook", reason="the phone's home screen is in front", attempt=launches + 1)
        await self._launch_facebook()
        return True

    async def discard_until_feed(self) -> None:
        """Back to the feed without publishing anything: a draft left by an earlier job is discarded."""
        dev = self.device
        home_taps = reveals = launches = editor_backs = 0
        feedless_frame = restarted = False
        for _ in range(8):
            try:
                found, _, lines = await self.wait_for("open facebook", [
                    FEED_PROMPT, "New post", "Create post", "New reel", "Post settings", "Reel settings", "Discard changes",
                    "Discard post", "Discard video", "Discard draft", screen.LEFT_UNFINISHED, "facebook"], timeout=12, evidence=False)
            except StepFailed as unknown:
                # A feed scrolled down hides its top and tab bars, so none of the feed's words show.
                # A flick brings the tab bar back; Home then jumps to the top. Back only when it does not.
                if reveals < TAB_BAR_REVEALS and home_taps < HOME_TAPS and "com.facebook" in (
                        await asyncio.to_thread(dev.focus) or ""):
                    reveals += 1
                    home = await self._reveal_home_tab()
                    if home:
                        home_taps += 1
                        self.log(event="feed", action="tap Home", attempt=home_taps, after="hidden tab bar")
                        await dev.tap(home)
                        await dev.settle(timeout=2.0)
                        continue
                if await self._relaunch_if_left(launches):
                    launches += 1
                    continue
                shown = str(unknown).split("screen shows ", 1)[-1]
                # A step of an intro Facebook opened over the feed: Back only steps back through it.
                lines = await dev.read()
                skip = screen.intro_skip(lines)
                if skip and "com.facebook" in (await asyncio.to_thread(dev.focus) or ""):
                    self.check_account(lines)
                    self.log(event="unknown screen", action="skip intro", screen=shown[:400])
                    await dev.tap(skip)
                    await dev.settle(timeout=2.0)
                    continue
                if screen.LOGGED_OUT_WINDOW in (await asyncio.to_thread(dev.focus) or ""):
                    dev.snapshot(f"logged_out_{int(time.time())}")
                    raise AccountBlocked(f"Facebook is logged out on this phone; it shows {shown[:300]}. "
                                         "Log this account in again on the phone.", kind=LOGGED_OUT)
                # The screen's own words, not the list of what was looked for: the list hid a logged-out
                # screen for days (December 2026).
                # A frozen "Processing" dialog over the reel editor takes no Back (December 2026: eight Backs left
                # the editor up and the next job found the phone there). Nothing was posted from it.
                editor = screen.reel_editor_shown(lines)
                if not restarted and (_reel_processing(lines) or (editor and editor_backs >= 2)):
                    restarted = True
                    self.log(event="unknown screen", action="restart facebook",
                             reason="processing dialog" if _reel_processing(lines) else "reel editor stays after Back",
                             screen=shown[:400])
                    try:
                        await asyncio.to_thread(dev.restart_facebook)
                    except PhoneError as refused:
                        self.log(event="unknown screen", action="restart failed", reason=str(refused)[:200])
                    else:
                        await dev.settle(quiet=1.0, timeout=LAUNCH_WAIT_S)
                        continue
                editor_backs += editor
                self.log(event="unknown screen", action="back", screen=shown[:400])
                await dev.key(KEY_BACK)
                continue
            # A checkpoint shows the "facebook" logo too, so it is told apart before Back is tried.
            self.check_account(lines)
            discard = screen.discard_button(lines)
            if discard:
                self.log(event="leftover", action="discard")
                await dev.tap(discard)
                await dev.sleep(1)
                continue
            if await self.close_interruption(lines):  # a sheet over the feed hides its composer
                await dev.settle(timeout=2.0)
                continue
            if screen.feed_bar(lines) and not match(lines, "New post"):
                if feed_prompt(lines):
                    self.feed_lines = lines
                    return
                home = None
                if home_taps < HOME_TAPS:
                    home = self._home_tab()
                    if not home and reveals < TAB_BAR_REVEALS:
                        home = await self._reveal_home_tab()
                        reveals += 1
                if home:  # Jump to the top first; if it does not work, fall back to bounded swipes.
                    home_taps += 1
                    self.log(event="feed", action="tap Home", attempt=home_taps)
                    await dev.tap(home)
                else:
                    self.log(event="feed", action="scroll to top")  # reopened part-way down the feed
                    await self.scroll(dev.pt(540, 700), dev.pt(540, 1900))
                    await self.scroll(dev.pt(540, 700), dev.pt(540, 1900))
                await dev.settle(timeout=2.0)  # read the feed where it stopped, not while it still moves
                continue
            if await self._relaunch_if_left(launches):
                launches += 1
                continue
            if found == FEED_PROMPT and not match(lines, "Create post"):
                # "What's on your mind?" with no feed bar read: Facebook's own screen, not a draft (Anlo Hemiel,
                # December 2026: Back here left Facebook again and again). Its frame is kept once, and the feed's
                # tab is tapped when it shows; Back only when it does not.
                if not feedless_frame:
                    feedless_frame = True
                    dev.snapshot(f"feed_bar_unread_{int(time.time())}")
                    self.log(event="feed", note="prompt without the feed bar", screen=texts(lines, 12))
                home = self._home_tab() if home_taps < HOME_TAPS else None
                if home:
                    home_taps += 1
                    self.log(event="feed", action="tap Home", attempt=home_taps, after="prompt without the feed bar")
                    await dev.tap(home)
                    await dev.settle(timeout=2.0)
                    continue
            self.log(event="leftover", screen=found, action="back")
            await dev.key(KEY_BACK)
            await dev.sleep(0.8)
        lines = await dev.read()  # the last pass may have just reached the top
        if screen.feed_bar(lines) and feed_prompt(lines):
            self.feed_lines = lines
            return
        self.check_account(lines)
        dev.snapshot(f"fail_feed_{int(time.time())}")
        raise StepFailed(f"open facebook: could not reach the feed; screen shows {texts(lines)}")

    async def _reveal_home_tab(self) -> Point | None:
        """A short quick flick up, so Facebook shows its hidden tab bar again; then the Home icon, if it shows."""
        dev = self.device
        self.log(event="feed", action="reveal tab bar")
        await self.scroll(dev.pt(540, 1000), dev.pt(540, 1350), duration=TAB_BAR_FLICK_S)
        await dev.settle(timeout=1.5)
        home = self._home_tab()
        if not home:
            self.log(event="feed", action="tab bar still hidden")
        return home

    def _home_tab(self) -> Point | None:
        """The tab that shows the posts feed: Home, or in the video-first layout the Feed tab at the bottom."""
        dev = self.device
        for name in FEED_TABS:
            found = dev.find_icon(name, below=dev.height / 2 if name == "feed_tab" else None)
            if found:
                return found
        return None

    # --- composing ----------------------------------------------------------------------------
    async def start_post(self, item: PostItem) -> None:
        """The composer with this job's media and caption."""
        # Warming can leave the feed far below its composer.
        await self.discard_until_feed()
        await self._clear_stuck_uploads()
        if item.kind == "reel" and await self._reel_from_create_menu():
            await self._pick_reel()
        else:
            try:
                await self._compose_from_gallery()
            except NotAReel as plain:
                self.log(event="route", step="create reel", reason=str(plain))
                await self.discard_until_feed()
                await self._compose_from_create_reel()
        await self.write_caption(item)

    async def _clear_stuck_uploads(self) -> None:
        """Before this job makes anything: a reel an earlier run left stuck in Facebook's upload queue
        ("Upload error") is discarded, so its error is never taken for this job's. Its Try again is never
        tapped: it belongs to a job this run cannot tell, and sending it again could post it twice. A bar
        Facebook offers no Discard for stays, and is counted as not this reel's."""
        dev = self.device
        self.others_upload_errors = 0
        if not screen.upload_error_lines(self.feed_lines):
            return
        lines = self.feed_lines
        for _ in range(STUCK_UPLOAD_CLEARS):
            errors = screen.upload_error_lines(lines)
            if not errors:
                break
            dev.snapshot(f"stuck_upload_{int(time.time())}")
            self.log(event="leftover", screen="stuck upload", bar=errors[0].text, action="discard")
            await dev.tap(match(lines, "See details", whole=True) or errors[0].point)
            try:
                _, discard, _ = await self.wait_for("stuck upload details", ["Discard post"], exact=True,
                                                    timeout=UPLOAD_DETAILS_WAIT_S, evidence=False,
                                                    handle_interruptions=False)
            except StepFailed:
                self.log(event="leftover", screen="stuck upload", action="kept", reason="no Discard post")
                await dev.key(KEY_BACK)
                break
            await dev.tap(discard)
            await dev.settle(timeout=2.0)
            lines = await dev.read()
            confirm = match(lines, "Discard", exact=True) or match(lines, "DISCARD", exact=True)
            if confirm:  # "Discard post?" asked once more
                await dev.tap(confirm)
                await dev.settle(timeout=2.0)
                lines = await dev.read()
        await self.discard_until_feed()
        self.others_upload_errors = len(screen.upload_error_lines(self.feed_lines))
        if self.others_upload_errors:
            self.log(event="leftover", screen="stuck upload", action="kept", count=self.others_upload_errors)

    def _own_upload_error(self, lines: list[Line]) -> bool:
        """An upload error bar that is this reel's. While this reel's own Uploading bar shows, every error
        bar beside it is another reel's; only one beyond those counts."""
        errors = len(screen.upload_error_lines(lines))
        if screen.uploading(lines):
            if errors > self.others_upload_errors:
                self.log(event="upload", state="another reel's error", count=errors)
                self.others_upload_errors = errors
            return False
        return errors > self.others_upload_errors

    async def _reel_from_create_menu(self) -> bool:
        """From the feed: its + menu, then Reel. False, with the menu closed, when this feed has neither."""
        dev = self.device
        # Facebook draws its + as a rounded square on some feeds and as a circle on others. The circle is
        # taken only from the top bar: further down a reel's settings have a dashed one (Share to story).
        plus = None
        for look in range(PLUS_LOOKS):
            if look:  # the top bar can still be sliding back in after Home brought the feed up
                await dev.settle(timeout=1.5)
            plus = dev.find_icon("create")
            if not plus:
                round_plus = dev.find_icon("create_round")
                plus = round_plus if round_plus and round_plus[1] < dev.pt(0, CREATE_BAR_BOTTOM)[1] else None
            if plus:
                break
        if not plus:
            dev.snapshot(f"no_plus_{int(time.time())}")
            self.log(event="route", step="create menu", reason="no + button on the feed")
            return False
        await dev.tap(plus)
        try:
            _, _, lines = await self.wait_for("create menu", ["Story", "Live"], exact=True, timeout=6)
            reel = screen.menu_reel(lines)
        except StepFailed:
            reel = None
        if not reel:
            self.log(event="route", step="create menu", reason="the + menu has no Reel")
            await dev.key(KEY_BACK)
            await self.discard_until_feed()
            return False
        await dev.tap(reel)
        return True

    async def _compose_from_gallery(self) -> None:
        dev = self.device
        point = await self.open_gallery()
        # The job's media was just saved, so it is the newest: the first cell, its circle top-right.
        offset = dev.pt(168, 110)
        cell = (point[0] + offset[0], point[1] + offset[1])
        # The grid's thumbnails draw after its "Gallery" title; a tap on a cell still loading does nothing.
        await dev.settle(timeout=2.0)
        await dev.tap(cell)
        # Picking can open the composer at once. Its own Next leads past the caption, so the prompts come first.
        # A tap that changed nothing (the picker still up, no Next) is tapped again: one more tap then
        # only selects what the first did not.
        for attempt in range(1, PICKER_TAPS + 1):
            last = attempt == PICKER_TAPS
            try:
                found, nxt, _ = await self.wait_for("picker selection", [VIDEO_PROMPT, PHOTO_PROMPT, FEED_PROMPT, "Next"],
                                                     timeout=10 if last else 4, whole=("Next",), evidence=last)
                break
            except StepFailed:
                if last or not match(await dev.read(), "Gallery", exact=True):
                    raise
                self.log(event="retry", step="picker selection", attempt=attempt + 1, reason="the tap opened nothing")
                await dev.tap(cell)
        if found == "Next":  # the composer's prompt may not have drawn yet
            await dev.settle(timeout=2.0)
            lines = await dev.read()
            found = next((prompt for prompt in (VIDEO_PROMPT, PHOTO_PROMPT, FEED_PROMPT) if match(lines, prompt)), found)
        if found == VIDEO_PROMPT:
            raise NotAReel("reel: Facebook opened a plain video post, not a reel; the video may not be 9:16")
        if found == "Next":
            if _picker_shown(lines):
                await dev.tap(match(lines, "Next", whole=True) or nxt)
            else:
                # The composer's own Next leads past the caption to Post settings, so it is never tapped before
                # the caption (profile_071, December 2026: OCR read the hint as "What's on" and "your mind?", so
                # the composer was not recognised, Next was tapped, and the post reached Post settings).
                self.log(event="wait", step="composer with media", reason="Next is the composer's, not the picker's")
        await self._wait_for_caption_field()

    async def _wait_for_caption_field(self) -> None:
        """The composer's empty caption field. A screen past it (Post settings) is backed out of, never shared:
        the caption has to go in first."""
        dev = self.device
        for attempt in range(1, SKIPPED_CAPTION_BACKS + 2):
            last = attempt > SKIPPED_CAPTION_BACKS
            found, _, _ = await self.wait_for("composer with media",
                                              CAPTION_PROMPTS + ([] if last else [*PAST_CAPTION_SCREENS]),
                                              timeout=30, rows=True)
            if found in CAPTION_PROMPTS:
                return
            self.log(event="leftover", screen=found, action="back to the caption", attempt=attempt)
            await dev.key(KEY_BACK)
            await dev.settle(timeout=2.0)

    async def _compose_from_create_reel(self) -> None:
        """From the feed: the profile's Create reel button, the newest video in its picker, then Next."""
        dev = self.device
        await self._tap_profile_picture()
        _, _, lines = await self.wait_for("profile", ["Create reel", "followers", "All", "Posts"], timeout=15)
        button = self._create_reel_button(lines)
        # The profile reopens where it was last scrolled to, so it is scrolled up to its header first. A new
        # Page's "Finish setting up your Page" card can push the button below the screen, so from the header
        # (its followers line) it is looked for further down.
        for _ in range(4):
            if button or match(lines, "followers"):
                break
            await self.scroll(dev.pt(540, 700), dev.pt(540, 1900))
            await dev.settle(timeout=2.0)
            lines = await dev.read()
            button = self._create_reel_button(lines)
        for _ in range(PROFILE_TAB_SCROLLS):
            if button:
                break
            self.log(event="route", step="create reel", action="scroll down")
            await self.scroll(dev.pt(540, 1700), dev.pt(540, 1150))
            await dev.settle(timeout=2.0)
            lines = await dev.read()
            button = self._create_reel_button(lines)
        if not button:
            dev.snapshot(f"fail_create_reel_{int(time.time())}")
            raise StepFailed("create reel: the button was not found on the profile")
        await dev.tap(button)
        # The small "Reel" button is not tapped again: a plain "Reel" match would take the "Reels" tab.
        await self._pick_reel(retap="Create reel" if match(lines, "Create reel") else None)

    def _create_reel_button(self, lines: list[Line]) -> Point | None:
        """The profile's "Create reel" button, or the small "Reel" button beside "Live" some Pages show instead."""
        button = match(lines, "Create reel")
        if button:
            return button
        chip = screen.profile_reel_chip(lines, self.device.pt(0, screen.CHIP_ROW_PX)[1])
        if chip:
            self.log(event="route", step="create reel", button="Reel beside Live")
        return chip

    async def _pick_reel(self, retap: str | None = None) -> None:
        """From the reel picker: the newest video, then Next, to the composer. Facebook may skip the editor
        and open the composer ("New reel", Add a caption, Share now) straight from the picker; nothing is
        tapped then, as the caption comes next. `retap` is the button that opened the picker: a tap Facebook
        ignored leaves it on screen, so it is tapped once more."""
        dev = self.device
        # The first cell, from the "Gallery" title (whether or not a Drafts row sits above the grid), or, in
        # the layout without that title, from the "Recents" chip in the filter row right above the grid.
        offsets = {"Gallery": dev.pt(68, 394), "Recents": dev.pt(75, 290)}
        for _ in range(2):
            found, anchor, lines = await self._wait_reel_picker([*offsets, "Allow access"], retap)
            retap = None
            # Facebook's own camera roll consent, shown in place of the grid the first time (posting needs it).
            for _ in range(CONSENT_TAPS):
                if found != "Allow access":
                    break
                self.log(event="interruption", kind="camera roll consent", step="reel picker", answer="Allow access")
                await dev.tap(anchor)
                found, anchor, lines = await self.wait_for("reel picker", [*offsets, "Allow access"], exact=True,
                                                           timeout=10)
            if found == "Allow access":
                dev.snapshot(f"fail_reel_picker_{int(time.time())}")
                raise StepFailed(f"reel picker: still asking for camera roll access; {texts(lines)}")
            if not await self._discard_unfinished_reel(lines):
                offset = offsets[found]
                cell = (anchor[0] + offset[0], anchor[1] + offset[1])
                # With access to selected media only, Facebook puts a "View all media" tile in the first cell
                # (under a "You've allowed access to select media" bar): the newest video is the next cell.
                tile = match(lines, "View all")
                if not tile and match(lines, "allowed access to select"):  # the bar is up, its grid still drawing
                    await dev.settle(timeout=2.0)
                    tile = match(await dev.read(), "View all")
                if tile:
                    cell = (tile[0] + dev.pt(GRID_CELL_PX, 0)[0], tile[1])
                    self.log(event="reel picker", layout="selected media", action="tap the cell after View all media")
                await dev.tap(cell)
                button, lines = await self._wait_reel_editor(retap=(found, cell))
                if button:
                    break
                if _reel_composer_shown(lines):
                    self.log(event="reel editor", layout="caption first", action="none, the composer is open")
                    return
                await self._discard_unfinished_reel(lines)
        else:
            raise StepFailed(f"reel picker: an unfinished reel keeps coming back; {texts(lines)}")
        # Next can be drawn before the editor takes taps (the clip still loading, its "Add audio" hint
        # sliding in), so a tap may leave the editor up. Next is tapped again while the editor stays.
        for attempt in range(1, 4):
            self.log(event="reel editor next", label=button.label or "(icon)", attempt=attempt)
            await dev.tap(button.point)
            try:
                await self.wait_for("composer with media", REEL_CAPTION_PROMPTS, timeout=10, evidence=attempt == 3)
                return
            except StepFailed:
                after = await dev.read()
                if _reel_composer_shown(after):
                    return  # it opened just as the wait ran out
                if _reel_processing(after):
                    await self._wait_processing()
                    return
                if _reel_composer_loading(after):
                    await self._wait_loading_composer()
                    return
                if attempt == 3:
                    raise
                again = self._editor_button(after)
                if not again:
                    dev.snapshot(f"fail_composer_with_media_{int(time.time())}")
                    raise
                self.log(event="retry", step="reel editor next", attempt=attempt + 1)
                button = again

    def _editor_button(self, lines: list[Line]) -> screen.ActionButton | None:
        """The reel editor's step forward: its blue button, found by colour and place, whatever its label.
        A label that posts (Share...) is never tapped here, as the caption comes after this screen; an
        unknown label stops the job with a screenshot, so a new word is added to the list rather than
        guessed. An icon with no label is tapped only once the editor's own toolbar is read."""
        button = screen.action_button(lines, self.device.judged_image())
        if not button:
            return None
        if button.kind == "forward" or (button.kind == "" and screen.reel_editor_shown(lines)):
            return button
        if button.kind == "":
            return None  # a blue shape before the editor has drawn its toolbar
        self.device.snapshot(f"fail_reel_editor_button_{int(time.time())}")
        if button.kind == "publish":
            raise StepFailed(f"reel editor: its blue button says {button.label!r}, which would post before "
                             "the caption; Facebook's layout changed; nothing was tapped")
        raise StepFailed(f"reel editor: its blue button says {button.label!r}, a label not known as a step "
                         f"forward ({', '.join(screen.FORWARD_LABELS)}); nothing was tapped")

    async def _wait_reel_picker(self, anchors: list[str], retap: str | None) -> tuple[str, Point, list[Line]]:
        """Until the reel picker shows. With `retap`, a screen still showing that button after a while (the
        tap that should have opened the picker was ignored) has it tapped once more."""
        dev = self.device
        if not retap:
            return await self.wait_for("reel picker", anchors, exact=True, timeout=15)
        try:
            return await self.wait_for("reel picker", anchors, exact=True, timeout=10, evidence=False)
        except StepFailed:
            again = match(await dev.read(), retap)
            if not again:
                dev.snapshot(f"fail_reel_picker_{int(time.time())}")
                raise
        self.log(event="retry", step="reel picker", tap=retap, reason="the button is still on screen")
        await dev.tap(again)
        return await self.wait_for("reel picker", anchors, exact=True, timeout=15)

    async def _wait_reel_editor(self, timeout: float = 30.0, retap: tuple[str, Point] | None = None,
                                retap_after: float = 10.0) -> tuple[screen.ActionButton | None, list[Line]]:
        """Until the editor's step-forward button shows (returned), or None: the unfinished-reel prompt, or the
        composer opened with no editor before it. The composer is checked before the button, as its own
        Share now is blue and must not be taken for an editor that would post.
        `retap` is the picker's anchor and the video cell tapped: a picker still up after `retap_after`
        seconds ignored that tap (its grid still drawing a video just added), so the cell is tapped once more."""
        dev = self.device
        start = dev.now()
        deadline = start + timeout
        lines: list[Line] = []
        while dev.now() < deadline:
            lines = await dev.read()
            if retap and dev.now() - start >= retap_after and match(lines, retap[0]) and match(lines, "Select multiple"):
                self.log(event="retry", step="reel picker", action="tap the video again", reason="the picker is still up")
                await dev.tap(retap[1])
                retap = None
                await dev.sleep(0.6)
                continue
            if match(lines, screen.LEFT_UNFINISHED) or _reel_composer_shown(lines):
                return None, lines
            if _reel_composer_loading(lines):
                return None, await self._wait_loading_composer()
            button = self._editor_button(lines)
            if button:
                return button, lines
            self.check_account(lines)
            if await self.close_interruption(lines):
                continue
            await dev.sleep(0.6)
        dev.snapshot(f"fail_reel_editor_{int(time.time())}")
        raise StepFailed(f"reel editor: no step-forward button appeared; screen shows {texts(lines)}")

    async def _wait_processing(self) -> None:
        """Facebook's "Processing" dialog after the editor's Next: waited out, then the caption field. Nothing is
        tapped meanwhile, as a second Next does nothing useful and the composer comes on its own."""
        dev = self.device
        self.log(event="reel editor", state="processing", action="wait")
        deadline = dev.now() + REEL_PROCESSING_S
        while dev.now() < deadline:
            await dev.sleep(2)
            lines = await dev.read()
            if _reel_composer_shown(lines):
                return
            if not _reel_processing(lines):
                break
        else:
            dev.snapshot(f"fail_reel_processing_{int(time.time())}")
            stuck = f"reel editor: Facebook was still processing the video after {REEL_PROCESSING_S} s; nothing was posted"
            # Back does not close a frozen dialog: only a restart leaves it. The unfinished reel Facebook may
            # offer back afterwards is discarded by the picker.
            self.log(event="reel editor", state="processing stuck", action="restart facebook", seconds=REEL_PROCESSING_S)
            try:
                activity = await asyncio.to_thread(dev.restart_facebook)
            except PhoneError as refused:
                self.log(event="reel editor", state="processing stuck", action="restart failed",
                         reason=str(refused)[:200])
                raise StepFailed(stuck) from refused
            self.log(event="reel editor", state="restarted", activity=activity)
            await dev.settle(quiet=1.0, timeout=LAUNCH_WAIT_S)
            raise ProcessingStuck(stuck)
        await self.wait_for("composer with media", REEL_CAPTION_PROMPTS, timeout=REEL_COMPOSER_LOAD_S)

    async def _wait_loading_composer(self) -> list[Line]:
        """A reel composer ("New reel", "Reel settings") is up but still loading: its caption field is waited
        for. Nothing is tapped, as its Share now would post."""
        self.log(event="reel composer", state="loading", action="wait for the caption field")
        try:
            _, _, lines = await self.wait_for("composer with media", REEL_CAPTION_PROMPTS, timeout=REEL_COMPOSER_LOAD_S,
                                              evidence=False)
        except StepFailed as slow:
            self.device.snapshot(f"fail_reel_composer_loading_{int(time.time())}")
            raise StepFailed(f"reel composer: still loading after {REEL_COMPOSER_LOAD_S} s; "
                             "nothing was tapped") from slow
        return lines

    async def _discard_unfinished_reel(self, lines: list[Line]) -> bool:
        """A stuck earlier job leaves a reel behind, and Facebook offers it back in the picker. This job has
        not started its own yet, so only the old one is lost."""
        if not match(lines, screen.LEFT_UNFINISHED):
            return False
        discard = match(lines, "DISCARD", exact=True)
        if not discard:
            raise StepFailed(f"reel picker: an unfinished reel without a Discard button; {texts(lines)}")
        self.log(event="leftover", screen="unfinished reel", action="discard")
        await self.device.tap(discard)
        await self.device.settle(timeout=2.0)
        return True

    async def open_gallery(self) -> Point:
        """From the feed: the composer, then its Gallery picker, past Facebook's camera roll consent
        (shown once; posting needs it). Returns the picker's "Gallery" title."""
        dev = self.device
        for last_try in (False, True):
            _, point, _ = await self.wait_for("feed", [FEED_PROMPT])
            await dev.tap(point)
            # Facebook shows a Gallery tile (tapped above its label), a list with a Photo/video row, or a bar
            # of icons where the photo icon comes first. OCR does not always read the bar's GIF, so the photo
            # icon is also looked for by its picture.
            try:
                found, entry, _ = await self.wait_for("composer", ["Gallery", "Photo/video", "GIF"], exact=True,
                                                      evidence=last_try, discard_old=True,
                                                      icons=("composer_photo",))
                break
            except StepFailed as missed:  # a tap while the feed still moves only stops it
                if last_try:
                    raise
                self.log(event="retry", step="composer", detail=str(missed)[:200])
                await self.discard_until_feed()
        photo = self._photo_icon_left_of(entry) if found == "GIF" else None
        if found == "composer_photo":
            await dev.tap(entry)
        elif photo:
            # The centred bar holds four or five icons (photo, [effects,] GIF, sticker, video), so the photo
            # icon's slot left of GIF varies; its picture on GIF's row says where it is.
            await dev.tap(photo)
        elif found == "GIF":
            # A full-width bar starts at the left edge; the newer floating bar is centred, with the photo
            # icon two slots (about 128 px each at 1080 wide) left of GIF.
            centred = entry[0] > dev.pt(400, 0)[0]
            await dev.tap((entry[0] - dev.pt(255, 0)[0] if centred else dev.pt(90, 0)[0], entry[1]))
        else:
            await dev.tap(entry if found == "Photo/video" else (entry[0], entry[1] - dev.pt(0, 35)[1]))
        found, point, lines = await self.wait_for("picker", ["Gallery", "Allow access", "Allow Facebook to access"],
                                                  timeout=15)
        for _ in range(2):  # Facebook's own camera roll consent, first time only; posting needs it
            if found == "Gallery" and not asks_camera_roll(lines):
                break
            target = match(lines, "Allow", exact=True) or match(lines, "Allow access", exact=True)
            if not target:
                raise StepFailed(f"picker: camera roll consent without an Allow button; {texts(lines)}")
            self.log(event="interruption", kind="camera roll consent", answer="Allow")
            await dev.tap(target)
            found, point, lines = await self.wait_for("picker", ["Gallery", "Allow"], timeout=10)
        if found != "Gallery" or asks_camera_roll(lines):
            raise StepFailed(f"picker: still asking for camera roll access; {texts(lines)}")
        return point

    def _photo_icon_left_of(self, gif: Point) -> Point | None:
        """The composer's photo icon on the GIF label's row and left of it, or None when not seen there."""
        icon = self.device.find_icon("composer_photo")
        if not icon:
            return None
        same_row = abs(icon[1] - gif[1]) < self.device.pt(0, 60)[1]
        return icon if same_row and icon[0] < gif[0] else None

    async def open_reel_picker(self) -> bool:
        """From the feed: + then Reel, past Facebook's camera roll consent, to the reel picker's grid. Nothing
        is picked. False, back on the feed, when this feed's + menu has no Reel. An older stuck reel offered
        back is discarded, as this step has made nothing of its own."""
        if not await self._reel_from_create_menu():
            return False
        dev = self.device
        anchors = ["Gallery", "Recents", "Allow access", "Allow Facebook to access"]
        for _ in range(CONSENT_TAPS + 2):
            found, point, lines = await self.wait_for("reel picker", anchors, timeout=15, whole=("Gallery", "Recents"))
            if await self._discard_unfinished_reel(lines):
                continue
            if found in ("Gallery", "Recents") and not asks_camera_roll(lines):
                return True
            target = match(lines, "Allow", exact=True) or match(lines, "Allow access", exact=True)
            if not target:
                dev.snapshot(f"fail_reel_picker_{int(time.time())}")
                raise StepFailed(f"reel picker: camera roll consent without an Allow button; {texts(lines)}")
            self.log(event="interruption", kind="camera roll consent", step="reel picker", answer="Allow")
            await dev.tap(target)
        dev.snapshot(f"fail_reel_picker_{int(time.time())}")
        raise StepFailed(f"reel picker: still asking for camera roll access; {texts(lines)}")

    async def get_ready(self) -> None:
        """First use after login: open a media picker once, so Facebook's own consent screens are answered
        before any job, then leave without posting. Facebook's icon is put on the home screen first. The
        picker is reached through + then Reel; the post composer's Gallery is the fallback, for a feed whose +
        menu has no Reel or whose reel picker did not open."""
        await self.pin_to_home_screen()
        await self.open_feed()
        reel_error = None
        try:
            if await self.open_reel_picker():
                self.log(event="gallery_ready", route="reel")
                await self.device.key(KEY_BACK)  # the picker; nothing was picked
                await self.discard_until_feed()
                return
        except StepFailed as missed:
            reel_error = missed
            self.log(event="route", step="get ready", reason=f"reel picker: {str(missed)[:200]}")
            await self.device.key(KEY_BACK)
            await self.discard_until_feed()
        try:
            await self.open_gallery()
        except StepFailed as composer_error:
            if reel_error:
                raise StepFailed(f"{reel_error}; then the post composer: {composer_error}") from composer_error
            raise
        self.log(event="gallery_ready", route="composer")
        await self.device.key(KEY_BACK)  # the picker, then the empty composer is discarded
        await self.discard_until_feed()

    async def _enter_text(self, text: str, kind: str) -> None:
        """Paste or type into the focused field. Paste is used for URLs, newlines and long captions;
        otherwise we type with per-chunk delays. A mid-type failure falls back to paste so one
        flaky keystroke doesn't lose the job."""
        if not text:
            return
        dev = self.device
        if _should_paste(text):
            self.log(event="input", kind=kind, method="paste", length=len(text))
            await dev.paste(text)
            return
        try:
            self.log(event="input", kind=kind, method="type", length=len(text))
            await dev.type_text(text)
        except Exception as typing_failed:
            self.log(event="input_fallback", kind=kind, reason=str(typing_failed)[:200])
            await dev.paste(text)

    async def write_caption(self, item: PostItem) -> None:
        """Paste never drops text, so the caption is not read back (OCR misreads it); the field only has to
        have left its empty prompt. A prompt still showing is given a moment, as the paste may still be drawing."""
        dev = self.device
        _, field_point, _ = await self.wait_for("caption field", CAPTION_PROMPTS, timeout=15, rows=True)
        if not item.caption:
            # A post with no caption: the composer is open and its field is left empty.
            self.log(event="caption", action="none, the post has no caption")
            return
        lines: list[Line] = []
        for attempt in range(1, CAPTION_TRIES + 1):
            # A paste before the field has taken the tap (no keyboard yet) goes nowhere and leaves it empty.
            await dev.tap(field_point)
            await self._wait_for_keyboard()
            await self._enter_text(item.caption, "caption")
            await dev.key(KEY_ESCAPE)
            lines = await dev.read()
            for _ in range(3):
                if not item.caption or not self._caption_prompt(lines):
                    break
                await dev.settle(timeout=1.0)
                lines = await dev.read()
            # Only a field still showing its empty prompt is pasted into again, so the caption cannot double.
            prompt = self._caption_prompt(lines)
            if not item.caption or not prompt or attempt == CAPTION_TRIES:
                break
            self.log(event="retry", step="caption", attempt=attempt + 1, reason="the field stayed empty")
            field_point = prompt
        if item.caption and self._caption_prompt(lines):
            dev.snapshot(f"fail_caption_{int(time.time())}")
            raise StepFailed(f"caption: the field is still empty after paste; screen shows {texts(lines, 10)}")
        done = match(lines, "Done", exact=True)
        if done and match(lines, "Add text", exact=True):  # this composer takes the caption on a screen of its own
            await dev.tap(done)

    async def publish(self, before_tap: Callable[[], None]) -> float:
        """Next, then SHARE or Post (photo) or Share now (reel); a Page's composer has POST, and its "New reel"
        screen has Share now under the caption, both with no Next. `before_tap` records the attempt as about to publish; from the
        tap on, the outcome is uncertain until confirmed. Returns the tap time."""
        dev = self.device
        await self._close_keyboard("before the composer's buttons")
        found, nxt, _ = await self.wait_for("composer next", ["Next", "Share now", "POST"], exact=True)
        if found == "Next":
            await dev.tap(nxt)
            # A video from the post composer can land on "New reel", which has Share now on it, not a settings screen.
            found, _, _ = await self.wait_for("settings", ["Post settings", "Reel settings", "Post audience", "New reel"],
                                              timeout=20)
        button = {"Post settings": "SHARE", "POST": "POST", "Post audience": "Post"}.get(found, "Share now")
        # The title shows before the button has finished drawing.
        _, point, _ = await self.wait_for(f"settings {button}", [button], exact=True, timeout=10,
                                          handle_interruptions=False)
        point = await self._wait_until_enabled(button, point)
        dev.snapshot("before_publish")
        before_tap()
        self.log(event="about_to_publish", screen=found)
        tapped = dev.now()
        await dev.tap(point)
        return tapped

    async def _close_keyboard(self, why: str) -> None:
        """A keyboard left up covers what is under it: on "New reel" a long caption pushes Share now below it
        (Cetria Ceet, December 2026, a 647-character caption). Escape does not close every keyboard (AOSP
        LatinIME stays up); Back, sent only while it is still shown, closes it and leaves the screen as it is."""
        dev = self.device
        if not await asyncio.to_thread(dev.keyboard_shown):
            return
        self.log(event="keyboard", action="hide", reason=why)
        await dev.key(KEY_ESCAPE)
        if await asyncio.to_thread(dev.keyboard_shown):
            await dev.key(KEY_BACK)
        await dev.settle(timeout=1.0)

    async def _wait_until_enabled(self, button: str, point: Point) -> Point:
        """A tap on a greyed-out button does nothing, so the post would wrongly count as maybe published.
        Facebook can keep Reel Settings' Share now grey until its list has been scrolled to the end, so the
        list above the pinned button is scrolled down first; a swipe only scrolls, it taps nothing. A toast
        ("All videos will now be posted as reels...") can cover the button: dark, so not grey, but a tap
        there lands on the toast. The button is tapped only while its label is read on screen and not
        grey. Returns where to tap."""
        dev = self.device
        waited_from = dev.now()
        state = None
        scrolls = 0
        while True:
            seen = match(await dev.read(), button, exact=True)
            if seen:
                point = seen
                if not screen.button_disabled(dev.judged_image(), point):
                    if state in (None, "settled"):
                        break
                    # It just turned blue or came out from under a toast: let it settle, then check again.
                    self.log(event="publish_button", state="enabled", seconds=round(dev.now() - waited_from))
                    await dev.settle(timeout=2.0)
                    state = "settled"
                    continue
            now = "disabled" if seen else "hidden"
            if now != state:
                self.log(event="publish_button", state=now, button=button)
                state = now
            if seen and scrolls < PUBLISH_ENABLE_SCROLLS:
                scrolls += 1
                self.log(event="publish_button", action="scroll settings", attempt=scrolls)
                await self.scroll(dev.pt(540, 1800), dev.pt(540, 800))
                await dev.settle(timeout=2.0)
                continue
            if dev.now() >= waited_from + PUBLISH_ENABLE_TIMEOUT_S:
                dev.snapshot(f"fail_publish_disabled_{int(time.time())}")
                why = "disabled" if seen else "covered or not shown"
                raise StepFailed(f"publish: Facebook kept {button} {why} for {PUBLISH_ENABLE_TIMEOUT_S} s; nothing was tapped")
            await dev.sleep(3 if seen else 1)
        return point

    async def wait_published(self, item: PostItem, tapped: float) -> float:
        """A photo shows on the feed with its caption and "Just now", or its upload bar showed and then
        stayed gone PHOTO_GONE_S; a reel is confirmed once the
        "Posting" bar has come and stayed gone, since the upload dies if Facebook is left or its Android user
        stopped early (it is then found on the profile for the comment). A Page
        returns to an empty composer after sharing; it also shows the feed's prompt, so the feed is
        told by its logo, and the composer is left with Back. The feed may come back without the
        prompt in view, so the prompt is not required. A reel made with Create reel lands back on
        the profile, on whichever tab it last showed, told by its followers line or Create reel."""
        self.upload_retry_bar = None
        self.upload_from = tapped
        self.upload_retries = 0
        await self._watch_upload(item)
        return self.device.now() - tapped

    async def _watch_upload(self, item: PostItem) -> None:
        """The watch of wait_published, from the start of the current upload (`upload_from`). After a tap on
        Facebook's "Try again" the new upload gets the whole watch again: its own time limits, its bar seen
        and gone, its progress lines. A photo whose bar showed and then stayed gone PHOTO_GONE_S counts as
        published without being found on the feed; a photo's bar may show at most PHOTO_UPLOAD_TIMEOUT_S.
        A reel's bar still up UPLOAD_STALL_S after it showed is a stalled upload: Facebook is force-stopped and
        started again (see _restart_facebook), and the confirm and never-seen times start over from there,
        within the same upload limit."""
        dev = self.device
        self.upload_seen = False
        self.upload_pending = False
        tapped = self.upload_from
        watch_from = tapped  # the start of the confirm and never-seen times: the tap, or Facebook's restart
        last_uploading = None
        bar_first = None  # when this watch first saw the upload bar
        last_progress = tapped
        bar_showing = False
        photo = item.kind == "photo"
        gone_s = PHOTO_GONE_S if photo else UPLOAD_GONE_S
        upload_limit = PHOTO_UPLOAD_TIMEOUT_S if photo else self.reel_upload_limit
        # Past the confirm time the watch goes on while the bar shows (up to the upload limit), and for the
        # time it takes to see a bar that went stay gone.
        while dev.now() < watch_from + PUBLISH_CONFIRM_TIMEOUT_S or (
                last_uploading is not None and dev.now() - last_uploading < gone_s + 5
                and (not bar_showing or dev.now() < tapped + upload_limit)):
            lines = await dev.read()
            bar_showing = False
            if await self.close_interruption(lines):
                continue
            if self._own_upload_error(lines):
                if not screen.upload_retrying(lines):
                    await self._retry_upload(lines)
                    tapped = watch_from = self.upload_from
                    self.upload_retry_bar = None
                    last_uploading = bar_first = None
                    last_progress = tapped
                    continue
                # Facebook tries again by itself: keep watching as for an upload in progress. Once the bar
                # goes, only the profile tells whether the retry worked.
                if self.upload_retry_bar is None:
                    self.upload_retry_bar = self._upload_retry(lines, tapped)
                    last_progress = dev.now()
                elif dev.now() - last_progress >= UPLOAD_PROGRESS_S:
                    self.log(event="upload", state="still retrying", seconds=round(dev.now() - tapped))
                    last_progress = dev.now()
                last_uploading = dev.now()
                bar_showing = True
                await dev.sleep(1.5)
                continue
            if screen.uploading(lines):
                if last_uploading is None:
                    dev.snapshot("upload_showing_after_restart" if self.upload_restarts else "upload_showing")
                    self.log(event="upload", state="showing", seconds=round(dev.now() - tapped), screen=texts(lines, 6))
                    last_progress = dev.now()
                elif dev.now() - last_progress >= UPLOAD_PROGRESS_S:
                    # The manager stops a runner silent for 12 min after the tap; an upload may take 15.
                    self.log(event="upload", state="still showing", seconds=round(dev.now() - tapped))
                    last_progress = dev.now()
                last_uploading = dev.now()
                bar_first = dev.now() if bar_first is None else bar_first
                bar_showing = True
                if (not photo and self.upload_retry_bar is None and self.upload_restarts < self.max_upload_restarts
                        and dev.now() - bar_first >= UPLOAD_STALL_S
                        and dev.now() < tapped + upload_limit - UPLOAD_NEVER_SEEN_S):
                    await self._restart_facebook(round(dev.now() - tapped))
                    watch_from = last_progress = dev.now()
                    last_uploading = bar_first = None
                    bar_showing = False
                    continue
            elif match(lines, "Create post"):
                self.log(event="leftover", screen="empty composer", action="back")
                await dev.key(KEY_BACK)
            elif screen.feed_bar(lines) or stories_feed(lines) or (
                    item.kind == "reel" and not match(lines, "Share now") and (
                    match(lines, "followers") or match(lines, "Create reel"))):
                if item.kind == "photo" and match(lines, "Just now") and (
                        not item.caption_key or match(lines, item.caption_key)):
                    dev.snapshot("publish_confirmed")
                    return
                if (photo and last_uploading is not None and dev.now() - last_uploading >= PHOTO_GONE_S
                        and self.upload_retry_bar is None and not self.upload_retries):
                    # The upload finished; the feed just did not put the post on top. After an upload
                    # error the bar going is no proof, so that case still ends as uncertain.
                    dev.snapshot("publish_confirmed")
                    self.upload_seen = True
                    self.log(event="upload", state="gone", seen=True, found_on_feed=False,
                             seconds=round(dev.now() - tapped), screen=texts(lines, 6))
                    return
                if item.kind == "reel" and (dev.now() - watch_from > UPLOAD_NEVER_SEEN_S if last_uploading is None
                                            else dev.now() - last_uploading >= UPLOAD_GONE_S):
                    dev.snapshot("publish_confirmed")
                    # After an upload error, or after Facebook was restarted over a stalled upload, the bar
                    # going is no proof: the profile confirms it.
                    self.upload_seen = (last_uploading is not None and self.upload_retry_bar is None
                                        and not self.upload_retries and not self.upload_restarts)
                    self.log(event="upload", state="gone", seen=self.upload_seen,
                             seconds=round(dev.now() - tapped), screen=texts(lines, 6))
                    return
            await dev.sleep(1.5)
        dev.snapshot("publish_unconfirmed")
        # Facebook may still hold the reel: its bar was up to the end, or it was restarted over a stalled one.
        self.upload_pending = bar_showing or (not photo and bool(self.upload_restarts))
        after = "the tap on Facebook's Try again" if self.upload_retries else "the publish tap"
        if self.upload_retry_bar is not None:
            raise PublishUncertain(f"Facebook still showed {self.upload_retry_bar!r} {round(dev.now() - tapped)} s "
                                   f"after {after}; it may retry on its own")
        if bar_showing:
            raise PublishUncertain(f"Facebook still showed its Posting bar {round(dev.now() - tapped)} s after "
                                   f"{after}; the upload may still finish")
        raise PublishUncertain(f"no confirmation within {PUBLISH_CONFIRM_TIMEOUT_S} s after {after}")

    async def _restart_facebook(self, seconds: int) -> None:
        """Facebook force-stopped and started again over a reel whose upload stalled. Facebook keeps the
        pending reel and resumes it on its next start, as it did when an account was opened again hours
        later (December 2026); nothing is tapped, so no new post can come of it. A phone that refuses
        the restart leaves the watch to go on as it was."""
        dev = self.device
        self.upload_restarts += 1
        # The resumed upload begins now: the profile looks and the first comment are timed from here, as
        # after Facebook's Try again.
        self.upload_from = dev.now()
        dev.snapshot("upload_stalled")
        self.log(event="upload", state="stalled", action="restart facebook", seconds=seconds,
                 attempt=self.upload_restarts)
        try:
            activity = await asyncio.to_thread(dev.restart_facebook)
        except PhoneError as refused:
            self.log(event="upload", state="stalled", action="restart failed", reason=str(refused)[:200])
            return
        self.log(event="upload", state="restarted", activity=activity)
        await dev.settle(quiet=1.0, timeout=LAUNCH_WAIT_S)

    # --- profile and first comment ------------------------------------------------------------
    async def _tap_profile_picture(self) -> None:
        """Taps the profile picture left of the composer once two reads in a row put the composer at the
        same height. Right after Home the feed can still move, and the stories row under the picture
        (Create story, Create reel) would then take the tap."""
        dev = self.device
        still = dev.pt(0, PROFILE_TAP_STILL_PX)[1]
        _, point, _ = await self.wait_for("feed for profile", [FEED_PROMPT])
        for _ in range(PROFILE_TAP_READS):
            await dev.settle(timeout=2.0)
            _, again, _ = await self.wait_for("feed for profile", [FEED_PROMPT])
            if abs(again[1] - point[1]) <= still:
                break
            self.log(event="feed", action="wait for the composer to stop", moved=round(again[1] - point[1]))
            point = again
        else:
            dev.snapshot(f"fail_feed_for_profile_{int(time.time())}")
            raise StepFailed("feed for profile: the feed kept moving; the profile picture was not tapped")
        await dev.tap((dev.pt(77, 0)[0], again[1]))  # profile picture left of the box

    async def _missed_profile_tap(self, timeout: float = 4.0) -> str | None:
        """What a profile tap opened instead of the profile: a create screen, or "the feed" when the tap
        did nothing (a tap on a list still moving only stops it). None: the profile, or a screen the tab
        search below can judge. The profile of a Page has a Create reel button too, so only a screen
        with the picker's Gallery and none of the profile's tabs counts as a create screen."""
        dev = self.device
        deadline = dev.now() + timeout
        on_feed = False
        while dev.now() < deadline:
            lines = await dev.read()
            if match(lines, "Posts", exact=True) or match(lines, "All", exact=True):
                return None
            if match(lines, "Gallery"):
                wrong = next((name for name in CREATE_SCREENS if match(lines, name)), None)
                if wrong:
                    return wrong
            on_feed = bool(screen.feed_bar(lines))  # the profile has no "facebook" bar
            if not on_feed:
                return None
            await dev.sleep(0.6)
        return "the feed" if on_feed else None

    async def open_profile(self, *, select_posts: bool = True) -> None:
        dev = self.device
        for attempt in range(1, PROFILE_TAP_TRIES + 1):
            await self._tap_profile_picture()
            wrong = await self._missed_profile_tap()
            if not wrong:
                break
            # A missed tap: close the create screen (it holds nothing yet) and tap again from the feed.
            self.log(event="profile_tap_missed", screen=wrong, attempt=attempt)
            dev.snapshot(f"profile_tap_missed_{attempt}")
            if wrong != "the feed":
                await dev.key(KEY_BACK)
                await dev.settle(timeout=2.0)
            if attempt == PROFILE_TAP_TRIES:
                raise StepFailed(f"profile: the profile tap opened {wrong} instead, {attempt} times")
            # Back can leave the feed a little scrolled, its top bar over the composer: Home first.
            await self.discard_until_feed()
        if not select_posts:
            return
        # A Page's profile has an All tab, with its Posts list further down. It reopens on the tab it
        # last showed, so the tab is tapped. Promo cards can push the tabs below the screen.
        timeout = 15
        for _ in range(PROFILE_TAB_SCROLLS):
            try:
                _, tab, _ = await self.wait_for("profile", ["Posts", "All"], exact=True, timeout=timeout,
                                                evidence=False)
                await dev.tap(tab)
                return
            except StepFailed:
                await self.scroll(dev.pt(540, 1700), dev.pt(540, 1150))
                await dev.settle(timeout=2.0)
                timeout = 3
        _, tab, _ = await self.wait_for("profile", ["Posts", "All"], exact=True, timeout=timeout)
        await dev.tap(tab)

    async def find_and_comment(self, item: PostItem, published_at: float, waits=None,
                               max_age_minutes: float | None = None) -> int:
        """Profile, Posts, newest first: this job's post, then its comment icon. A few looks with a
        refresh between them (more for a reel); then the comment is skipped. Returns the look that
        found the post. Each look that misses keeps a screenshot of the profile it saw."""
        attempt = await self._look_for_post(item, published_at, waits, max_age_minutes, "comment")
        await self.write_comment(item)
        return attempt

    async def confirm_on_profile(self, item: PostItem, tapped: float) -> int:
        """A reel counts as published only once it shows on the profile: its "Uploading" bar can go and
        Facebook still fail it later ("Upload error. Retrying..."). The same looks as the first comment's,
        from the publish tap; nothing is tapped on the post. While Facebook retries, the looks go on, since
        the retry may still post it. Returns the look that found it; raises PublishUncertain when it never
        showed, or at once when Facebook showed an upload error it is not retrying."""
        self.upload_from = max(self.upload_from, tapped)
        try:
            while True:
                try:
                    return await self._look_for_post(item, self.upload_from, None, None, "confirm")
                except UploadRetried:
                    # The new upload is watched like the first, then the looks start over from its tap.
                    await self._watch_upload(item)
        except StepFailed as unseen:
            if self.upload_retry_bar is not None:
                raise PublishUncertain(f"Facebook showed {self.upload_retry_bar!r} after the publish tap and the "
                                       f"reel did not show on the profile; it may retry on its own") from unseen
            raise PublishUncertain(str(unseen)) from unseen

    async def _look_for_post(self, item: PostItem, published_at: float, waits, max_age_minutes: float | None,
                             purpose: str) -> int:
        """The looks for this job's post on the profile. For "comment" a found post's comment sheet is
        opened; for "confirm" the post is only seen."""
        dev = self.device
        waits = comment_waits(item.kind) if waits is None else waits
        last_miss = None
        for attempt, _ in enumerate(waits, 1):
            remaining = published_at + sum(waits[:attempt]) - dev.now()
            if remaining > 0:
                await dev.sleep(remaining)
            allowed = max_age_minutes if max_age_minutes is not None else NEW_POST_MAX_MINUTES
            next_wait = waits[attempt] if attempt < len(waits) else None
            try:
                if attempt == 1 or not await self.on_profile():
                    # First look, or the last one left the profile (a missed tap can open a create screen
                    # or leave the home feed showing): open it again rather than scan another screen.
                    if attempt > 1:
                        self.log(event="reopen profile", attempt=attempt)
                    await self.open_feed()
                    if purpose == "confirm":
                        feed = await dev.read()
                        if self._own_upload_error(feed):
                            if not screen.upload_retrying(feed):
                                await self._retry_upload(feed)
                                raise UploadRetried()
                            if self.upload_retry_bar is None:
                                self.upload_retry_bar = self._upload_retry(feed, published_at)
                            else:
                                self.log(event="upload", state="retrying", attempt=attempt,
                                         seconds=round(dev.now() - published_at))
                    await self.open_profile()
                else:
                    await self.refresh_profile()
            except StepFailed as unopened:
                # Not this look's post missing, only the profile not reached: the next look opens it again.
                last_miss = str(unopened)[:200]
                self.log(event="retry", step="open profile", attempt=attempt, reason=last_miss, next_wait=next_wait)
                continue
            # The tab tap can leave the list with this job's post header under the sticky tab bar, so
            # each look scans down from the top of the profile, where that header passes in view.
            await self.profile_to_top()
            if await self.scan_profile(item, allowed, attempt, open_comment=purpose == "comment"):
                return attempt
            last_miss = None
            self.log(event="retry", step="find post", purpose=purpose, attempt=attempt, next_wait=next_wait)
        what = "comment skipped" if purpose == "comment" else f"{item.kind} not confirmed"
        if last_miss:
            raise StepFailed(f"{what}: the profile did not open on the last look; {last_miss}")
        raise StepFailed(f"{what}: the post did not show on the profile after {len(waits)} looks")

    async def _retry_upload(self, lines: list[Line]) -> None:
        """Facebook stopped the upload ("Upload error. See details"): its bar is tapped and, on the sheet it
        opens, Facebook's own "Try again", which re-sends the same pending reel; no new post is made. At most
        UPLOAD_RETRIES times. Sets `upload_from` to the tap. Raises PublishUncertain when the retries are used
        up or the sheet offers no such button; then nothing on it is tapped and it is closed with Back."""
        dev = self.device
        error = self._upload_error(lines, self.upload_from)
        if not self.allow_upload_retry:
            raise PublishUncertain(f"{error}; the recheck never taps Facebook's Try again")
        if self.upload_retries >= UPLOAD_RETRIES:
            raise PublishUncertain(f"{error} (again after {self.upload_retries} tap on Facebook's Try again)")
        # OCR may read "See details" as a line of its own: that link, else the bar it sits in.
        bar = match(lines, "See details", whole=True) or next(
            line.point for line in lines if screen.upload_failed([line]) and not screen.upload_retrying([line]))
        await dev.tap(bar)
        deadline = dev.now() + UPLOAD_DETAILS_WAIT_S
        sheet: list[Line] = []
        button = None
        while dev.now() < deadline:
            sheet = await dev.read()
            button = next((point for label in UPLOAD_RETRY_BUTTONS
                           if (point := match(sheet, label, whole=True))), None)
            if button:
                break
            await dev.sleep(0.6)
        dev.snapshot("upload_error_details")
        details = texts(sheet, 8)
        if not button:
            self.log(event="upload", state="error", action="no Try again", details=details)
            await dev.key(KEY_BACK)
            raise PublishUncertain(f"{error}; its details offered no Try again: {details}")
        self.upload_retries += 1
        self.log(event="upload", state="error", action="try again", attempt=self.upload_retries, details=details)
        await dev.tap(button)
        self.upload_from = dev.now()
        await dev.settle(timeout=2.0)
        dev.snapshot("upload_retried")

    def _upload_retry(self, lines: list[Line], tapped: float) -> str:
        """Facebook's "Upload error. Retrying..." bar first seen: kept as evidence; the watch goes on."""
        self.device.snapshot("upload_error")
        bar = next((line.text for line in lines if screen.upload_retrying([line])), "")
        self.log(event="upload", state="retrying", seconds=round(self.device.now() - tapped), bar=bar)
        return bar

    def _upload_error(self, lines: list[Line], tapped: float) -> PublishUncertain:
        """Facebook's "Upload error" bar: not published, yet Facebook may retry on its own, so uncertain."""
        self.device.snapshot("upload_error")
        self.upload_error_seen = True
        bar = next((line.text for line in lines if screen.upload_failed([line])), "")
        self.log(event="upload", state="error", seconds=round(self.device.now() - tapped), bar=bar)
        return PublishUncertain(f"Facebook showed {bar!r} after the publish tap; it may retry on its own")

    async def on_profile(self) -> bool:
        """The account's own profile shows: its tabs or its followers/friends line, and not the feed's
        "facebook" bar. A look that ended elsewhere (a create screen, the home feed) is not scanned."""
        lines = await self.device.read()
        if screen.feed_bar(lines) or match(lines, "Gallery"):
            return False
        return bool(match(lines, "Posts", exact=True) or match(lines, "All", exact=True)
                    or match(lines, "followers") or match(lines, "friends"))

    async def profile_to_top(self) -> bool:
        """Swipes up until the profile's "followers" line shows. False when it never did."""
        dev = self.device
        for _ in range(PROFILE_TOP_SCROLLS):
            lines = await dev.read()
            if match(lines, "followers") and not screen.feed_bar(lines):
                return True
            await self.scroll(dev.pt(540, 800), dev.pt(540, 2000))
        self.log(event="profile_top", found=False)
        return False

    async def refresh_profile(self) -> None:
        """Back to the top of the profile, pull to refresh, then the Posts tab again."""
        dev = self.device
        await self.profile_to_top()
        await self.scroll(dev.pt(540, 900), dev.pt(540, 2000))
        await dev.sleep(3)
        tab = match(await dev.read(), "Posts", exact=True)
        if tab:
            await dev.tap(tab)

    async def scan_profile(self, item: PostItem, allowed_minutes: float, attempt: int,
                           open_comment: bool = True) -> bool:
        """Scrolls the Posts list for the newest post by its time label. Pinned posts are skipped; a post
        older than this job ends the look, since this job's post would be above it. The list can still
        sit with only this job's media in view, its header under the sticky tab bar and the older post
        below, so before an older post ends the look the list is dragged back down by that older post's
        time label (a drag that starts on autoplaying video may not scroll). Each back-up logs how far
        the label moved. A post seen without its comment button is remembered: after the next drag down, the
        button above the next older post is its own, even with its label gone under the tab bar. Scans
        down with slow drags that do not fling past a header. True once the
        comment sheet is open, or without `open_comment` once the post and its comment button are seen."""
        dev = self.device
        backed_up = 0
        fresh_above = False  # this job's post was seen without its comment button: its row is further down
        dragged: Line | None = None  # the older post's label a back-up dragged, to measure the move
        for scroll in range(12):
            await dev.settle(timeout=2.0)  # autoplaying video keeps the profile from ever being still
            lines = await dev.read()
            if dragged is not None:
                moved = self._label_moved(dragged, lines)
                self.log(event="back_up_moved", step="find post", attempt=attempt, back_up=backed_up,
                         moved=moved, scrolled=moved == "gone" or moved >= PROFILE_MOVED_MIN)
                dragged = None
            pinned = [line.point[1] for line in lines if line.text.strip().casefold().startswith("pinned")]

            def near_pin(y: float) -> bool:
                return any(0 <= y - pin < dev.pt(0, 160)[1] for pin in pinned)

            # This job's post is the newest unpinned one: its time label is within the allowed age. The
            # caption is not read; its preview can be cut off or hidden under the profile's tab bar.
            fresh = [line.point for line in lines if (screen.post_age_minutes(line.text) or 0) <= allowed_minutes
                     and screen.post_age_minutes(line.text) is not None and not near_pin(line.point[1])]
            anchor = fresh[0] if fresh else None
            icon, label_hidden = None, False
            if anchor:
                # Another recent post below it on screen bounds the search: its button is not this one's.
                after = [point[1] for point in fresh[1:] if point[1] > anchor[1]]
                icon = dev.find_icon("comment", below=anchor[1], above=min(after) if after else None)
                # A tall reel keeps its comment row below the screen, and the swipe that brings the row up
                # can hide the time label under the sticky tab bar (Perra Chell, Pixel 6, December 2026).
                fresh_above = icon is None
            elif fresh_above:
                # This job's post was seen just above: a comment button above the next older post is its own.
                older = [line.point[1] for line in lines if (screen.post_age_minutes(line.text) or 0) > allowed_minutes
                         and not near_pin(line.point[1])]
                icon = dev.find_icon("comment", above=min(older) if older else None)
                label_hidden = icon is not None
                fresh_above = bool(icon is None and not older)
            if icon and not open_comment:
                # A post drawn with its comment button is on Facebook, not a placeholder still posting.
                self.log(event="found", step="post", purpose="confirm", attempt=attempt, scroll=scroll,
                         **({"label": "under the tab bar"} if label_hidden else {}))
                dev.snapshot("publish_post_found")
                return True
            if icon:
                self.log(event="found", step="post", attempt=attempt, scroll=scroll,
                         **({"label": "under the tab bar"} if label_hidden else {}))
                dev.snapshot("comment_post_found")
                await dev.tap(icon)
                try:
                    await self.wait_for("comment sheet", COMMENT_BOX, timeout=6)
                    return True
                except StepFailed:
                    dev.snapshot(f"comment_icon_no_sheet_{attempt}_{scroll}")
                    self.log(event="retry", step="comment icon")
                    continue
            if not anchor:
                for line in lines:
                    age = screen.post_age_minutes(line.text)
                    if age is not None and age > allowed_minutes and not near_pin(line.point[1]):
                        if backed_up < PROFILE_BACK_UP_SCROLLS:
                            backed_up += 1
                            self.log(event="back_up", step="find post", attempt=attempt, reason=f"a post {age} min old")
                            if backed_up == 1:
                                dev.snapshot(f"comment_look_{attempt}_before_back_up")
                            await self._drag_down_from(line)
                            dragged = line
                            break
                        self.log(event="stop", step="find post", attempt=attempt,
                                 reason=f"reached a post {age} min old")
                        dev.snapshot(f"comment_look_{attempt}_post_not_there")
                        return False
                else:
                    await self._scan_down()
                continue
            await self._scan_down()
        dev.snapshot(f"comment_look_{attempt}_post_not_there")
        return False

    async def _scan_down(self) -> None:
        dev = self.device
        await self.scroll(dev.pt(540, 1600), dev.pt(540, 1150), duration=PROFILE_SCAN_SWIPE_S)

    async def _drag_down_from(self, label: Line) -> None:
        """Drags the list down about 600 px, starting on an older post's time label: text, not video.
        A label low on the screen leaves no room for the drag, so it then starts higher up instead."""
        dev = self.device
        x = dev.pt(540, 0)[0]
        y = min(label.point[1], dev.pt(0, 1400)[1])
        await self.scroll((x, y), (x, y + dev.pt(0, 600)[1]), duration=PROFILE_SCAN_SWIPE_S)

    def _label_moved(self, label: Line, lines: list[Line]) -> int | str:
        """How far (1080-wide px) a dragged time label moved down; "gone" when it left the screen.
        Below PROFILE_MOVED_MIN the drag did not scroll the list."""
        same = [line.point[1] for line in lines if line.text.strip() == label.text.strip()]
        if not same:
            return "gone"
        moved = min(same, key=lambda y: abs(y - label.point[1])) - label.point[1]
        return round(moved * 1080 / self.device.pt(1080, 0)[0])

    async def write_comment(self, item: PostItem) -> None:
        dev = self.device
        _, box, _ = await self.wait_for("comment box", COMMENT_BOX, timeout=10)
        await dev.tap(box)
        await self._enter_text(item.comment, "comment")
        key = screen.caption_key(item.comment)
        if key and not match(await dev.read(), key[:16]):
            # Something else is in the box (or nothing): never send it. Clear by leaving the sheet.
            raise StepFailed("comment: the box does not show the comment after paste; not sent")
        send = None
        for _ in range(5):
            send = dev.find_icon("send")
            if send:
                break
            await dev.sleep(0.6)
        if not send:
            raise StepFailed("comment: the send arrow was not found")
        self.log(event="about_to_comment")
        await dev.tap(send)
        if key:
            try:
                await self.wait_for("comment shown", [key[:16]], timeout=15, evidence=False)
            except StepFailed as unseen:
                dev.snapshot("comment_not_confirmed")
                raise CommentUncertain(str(unseen)) from unseen
        else:
            await dev.sleep(3)
        dev.snapshot("comment_posted")
        for _ in range(3):
            await dev.key(KEY_BACK)
