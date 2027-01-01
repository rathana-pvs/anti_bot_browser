"""Reading Facebook's phone screens: OCR lines, text matching, icon templates and post ages.

Pure functions over a frame and its OCR lines, so flows can be tested with scripted screens. The OCR is
English only; captions in other languages are matched only as "not empty".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "phone"
# Templates were cut from full-resolution (1080 px wide) screenshots.
TEMPLATE_WIDTH = 1080
ICON_THRESHOLD = 0.85
MIN_SCORE = 0.7

Point = tuple[float, float]


@dataclass(frozen=True)
class Line:
    text: str
    point: Point


def lines_from_ocr(results) -> list[Line]:
    """`readtext` results (box, text, score) as lines with centres, low-confidence ones dropped."""
    return [Line(text, (sum(p[0] for p in box) / 4, sum(p[1] for p in box) / 4))
            for box, text, score in results if score >= MIN_SCORE]


def squash(value: str) -> str:
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def match(lines: list[Line], wanted: str, exact: bool = False, whole: bool = False) -> Point | None:
    """Exact for button labels; otherwise ignoring case, spaces and punctuation, which OCR sometimes
    merges or drops in longer text such as captions. `whole` is for a button whose icon OCR may read
    too ("→ Next"): the line must be the label alone, so a caption with the word in it is not taken."""
    key = squash(wanted)
    for line in lines:
        text = squash(line.text)
        if (line.text.strip() == wanted) if exact else (text == key if whole else (key and key in text)):
            return line.point
    return None


def joined_rows(lines: list[Line], tolerance: float) -> list[Line]:
    """Each row of two or more pieces (centres within `tolerance` up or down) as one line, read left to right,
    at its leftmost piece. OCR can split a light grey hint in two at a word gap (profile_071, December 2026:
    the New post composer's "What's on your mind?" read as "What's on" and "your mind?")."""
    rows: list[list[Line]] = []
    for line in sorted(lines, key=lambda line: line.point[1]):
        if rows and abs(line.point[1] - rows[-1][0].point[1]) <= tolerance:
            rows[-1].append(line)
        else:
            rows.append([line])
    joined = []
    for row in rows:
        if len(row) > 1:
            row.sort(key=lambda line: line.point[0])
            joined.append(Line(" ".join(line.text for line in row), row[0].point))
    return joined


# Facebook's top bar: the "facebook" logo, or in its video-first layout (December 2026) "Feed" with the ☰ before
# it, which OCR may read into the same line ("≡ Feed"). The title only counts among the screen's top lines
# (the status bar's come first), so a post's text that says "Feed" is never taken for it.
FEED_TITLE_LINES = 4


def feed_title(lines: list[Line]) -> Point | None:
    """The video-first layout's "Feed" title at the top of the posts feed."""
    for line in sorted(lines, key=lambda line: line.point[1])[:FEED_TITLE_LINES]:
        if squash(line.text) == "feed":
            return line.point
    return None


# The lowercase logo, alone or with the ☰ before it read into the same line. Some OCR models (PP-OCRv6)
# read the ☰ as "≡" or "三": one character that is no ASCII letter or digit, then the logo. "Keep Facebook
# open." or a post that names Facebook is never taken for it.
LOGO = "facebook"
MENU_BEFORE_LOGO = re.compile(r"[^A-Za-z0-9\s]\s?facebook")


def _logo(lines: list[Line]) -> Line | None:
    for line in lines:
        text = line.text.strip()
        if text == LOGO or MENU_BEFORE_LOGO.fullmatch(text):
            return line
    return None


def feed_bar(lines: list[Line]) -> Point | None:
    """The posts feed's top bar: the "facebook" logo or the "Feed" title."""
    logo = _logo(lines)
    return logo.point if logo else feed_title(lines)


def menu_before_logo(lines: list[Line]) -> bool:
    """The ☰ was read into the logo's line, so it sits left of the logo. That line's centre then lies
    left of the logo's own, so its position alone cannot tell."""
    logo = _logo(lines)
    return bool(logo and logo.text.strip() != LOGO)


def same_screen(before: list[Line], after: list[Line], tolerance: float = 15.0) -> bool:
    """True when a swipe did not move the list: nearly every line still reads the same in the same
    place. Needs a few lines either side, so a blank or loading screen never counts as the end."""
    if len(before) < 3 or len(after) < 3:
        return False
    kept = sum(any(squash(a.text) == squash(b.text) and abs(a.point[1] - b.point[1]) <= tolerance for b in before)
               for a in after)
    return kept >= 0.8 * max(len(before), len(after))


_UPLOAD_BAR = ("posting", "uploading", "finishingup", "processing", "keepfacebookopen")


# Facebook's bar when an upload failed, such as "Upload error. Retrying..."; it may retry on its own.
_UPLOAD_ERROR_BAR = ("uploaderror", "couldntupload", "couldntpost", "postfailed", "uploadfailed")


def upload_failed(lines: list[Line]) -> bool:
    """Facebook's bar saying an upload failed. A longer line is a post in the feed."""
    return any(len(key) <= 40 and key.startswith(_UPLOAD_ERROR_BAR) for key in (squash(line.text) for line in lines))


def upload_error_lines(lines: list[Line]) -> list[Line]:
    """Each upload error bar on screen, one line per reel."""
    return [line for line in lines if upload_failed([line])]


def upload_retrying(lines: list[Line]) -> bool:
    """Facebook's error bar that says it is trying the upload again ("Upload error. Retrying..."),
    unlike one that stopped ("Upload error. See details")."""
    return any(upload_failed([line]) and "retrying" in squash(line.text) for line in lines)


def uploading(lines: list[Line]) -> bool:
    """Facebook's upload bar, such as "Posting... Keep Facebook open." A longer line is a post in the feed."""
    return any(len(key) <= 40 and key.startswith(_UPLOAD_BAR) for key in (squash(line.text) for line in lines))


def button_disabled(image: np.ndarray | None, point: Point) -> bool:
    """A publish button Facebook has greyed out: light grey above its label. Blue is enabled; anything
    else, such as a label with no button shape, is not treated as disabled."""
    if image is None:
        return False
    scale = image.shape[1] / TEMPLATE_WIDTH
    x, y = int(point[0]), int(point[1] - 40 * scale)
    half = int(40 * scale)
    patch = image[max(0, y - 2):y + 3, max(0, x - half):x + half]
    if patch.size == 0:
        return False
    blue, green, red = np.median(patch.reshape(-1, 3), axis=0)
    return max(blue, green, red) - min(blue, green, red) < 30 and 180 < min(blue, green, red) < 245


# A screen's main action button: Facebook's blue filled shape in the bottom-right of the toolbar. It is found
# by colour and place, so a renamed label or a new icon still finds it; its label only says what a tap does.
BOTTOM_STRIP = 0.85  # the toolbar under a reel's video; a video's own text never reaches it
# OpenCV HSV (hue 0-180) for Facebook blue, about RGB (8, 101, 255); a video's blue cannot reach the strip.
_BLUE_LOW, _BLUE_HIGH = (95, 150, 150), (125, 255, 255)
_BUTTON_MIN = 60  # px across at 1080 wide; the round Next is about 125
_BUTTON_LABEL_BELOW = 80  # px at 1080 wide: how far under a round button its label can sit
FORWARD_LABELS = ("Next", "Continue", "Done")
PUBLISH_LABELS = ("Share", "Share now", "Post", "Post now", "Publish")  # a tap posts: never a step forward
EDITOR_TOOLS = ("Audio", "Edit", "Effects", "Text", "Stickers", "Captions")
_TOOL_KEYS = {squash(tool) for tool in EDITOR_TOOLS}


@dataclass(frozen=True)
class ActionButton:
    point: Point
    label: str  # what OCR read on or under it; "" for an icon alone
    kind: str  # "forward", "publish", or "unknown" for a label on neither list


def _distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def _near(key: str, label: str) -> bool:
    """OCR misreads a letter or two ("Contlnue"): one off from 5 letters, two from 8. Shorter words must be
    exact, as one letter turns the toolbar's "Text" into "Next"."""
    want = squash(label)
    allowed = 2 if len(want) >= 8 else 1 if len(want) >= 5 else 0
    return key == want or (allowed > 0 and abs(len(key) - len(want)) <= allowed and _distance(key, want) <= allowed)


def label_kind(text: str) -> str:
    """"publish" first, so a misread publish label can never pass as a forward one; "" for no label."""
    key = squash(text)
    if not key:
        return ""
    if any(_near(key, label) for label in PUBLISH_LABELS):
        return "publish"
    if any(_near(key, label) for label in FORWARD_LABELS):
        return "forward"
    return "unknown"


def _blue_box(image: np.ndarray | None) -> tuple[float, float, float, float] | None:
    """The box (left, top, right, bottom) of the largest round or pill-shaped Facebook-blue shape in the
    bottom strip that reaches the right half. The whole width is searched, so a wide bar (Share now) is
    seen whole and its label, in its middle, is read."""
    if image is None:
        return None
    height, width = image.shape[:2]
    top = int(height * BOTTOM_STRIP)
    hsv = cv2.cvtColor(image[top:], cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, _BLUE_LOW, _BLUE_HIGH)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    least = _BUTTON_MIN * width / TEMPLATE_WIDTH
    best = None
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < least or h < least or x + w <= width / 2 or cv2.contourArea(contour) < 0.6 * w * h:
            continue  # a circle fills 0.79 of its box, a rounded bar more
        if best is None or w * h > best[2] * best[3]:
            best = (x, y, w, h)
    if best is None:
        return None
    x, y, w, h = best
    return float(x), float(top + y), float(x + w), float(top + y + h)


def blue_button(image: np.ndarray | None) -> Point | None:
    """The centre of the screen's blue action button (see `_blue_box`)."""
    box = _blue_box(image)
    return None if box is None else ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _label_in(lines: list[Line], box: tuple[float, float, float, float], width: int) -> str:
    """Text inside the button or just under it (a round button's label sits below). One- or two-character
    reads are dropped: OCR reads icons, such as the arrow, as stray letters ("e", "0")."""
    scale = width / TEMPLATE_WIDTH
    pad = 20 * scale
    left, top, right, bottom = box
    near = [line for line in lines if len(squash(line.text)) > 2
            and left - pad <= line.point[0] <= right + pad and top - pad <= line.point[1] <= bottom + _BUTTON_LABEL_BELOW * scale]
    # A tool's own label beside the button ("Captions") is not the button's, even when OCR joins the two
    # into one line ("Captions Next").
    words = [word for line in sorted(near, key=lambda line: line.point[1])
             for word in line.text.split() if squash(word) not in _TOOL_KEYS]
    return " ".join(words).strip()


def action_button(lines: list[Line], image: np.ndarray | None) -> ActionButton | None:
    """The screen's blue action button and what its label means. With no blue shape seen (or no frame),
    a known label alone on its line in the bottom strip; an unknown word there is not taken for a button."""
    box = _blue_box(image)
    if box:
        label = _label_in(lines, box, image.shape[1])
        return ActionButton(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), label, label_kind(label))
    top = image.shape[0] * BOTTOM_STRIP if image is not None else None
    for line in sorted(lines, key=lambda line: -line.point[1]):
        if top is not None and line.point[1] < top:
            break
        kind = label_kind(line.text)
        if kind in ("forward", "publish"):
            return ActionButton(line.point, line.text.strip(), kind)
    return None


def reel_editor_shown(lines: list[Line]) -> bool:
    """The reel editor's own toolbar, read whole, so a video's text cannot fake it."""
    return sum(match(lines, tool, whole=True) is not None for tool in EDITOR_TOOLS) >= 2


def menu_reel(lines: list[Line]) -> Point | None:
    """The + menu's Reel row. OCR can read its icon as a letter, so "B Reel" counts; a longer text
    behind the menu does not."""
    for line in lines:
        key = squash(line.text)
        if key.endswith("reel") and len(key) <= 6:
            return line.point
    return None


def texts(lines: list[Line], limit: int = 12) -> list[str]:
    return [line.text for line in lines][:limit]


def caption_key(caption: str) -> str:
    """The part of a caption used to find it on screen: its first English words, about 20 characters.
    Empty when the caption has nothing OCR can read back (other scripts, emoji only)."""
    readable = re.sub(r"[^\x20-\x7e]", " ", caption)
    words = " ".join(readable.split())
    return words[:20] if len(squash(words[:20])) >= 6 else ""


def load_templates(names=("comment", "send", "home_tab", "feed_tab", "create", "create_round", "composer_photo",
                          "page_edit_toolbar", "page_edit_cover", "page_edit_action",
                          "page_edit_options", "page_toolbar_options")) -> dict[str, np.ndarray]:
    templates = {name: cv2.imread(str(TEMPLATE_DIR / f"{name}.png")) for name in names}
    missing = [name for name, image in templates.items() if image is None]
    if missing:
        raise FileNotFoundError(f"Phone templates missing in {TEMPLATE_DIR}: {missing}")
    return templates


# How far from its 1080-wide size an icon is searched for, when not the default ±6 %. Facebook draws its +
# about 6 % smaller than the template on many phones, right at the default's edge, so a bit smaller still
# was missed.
# The comment button: a Samsung S10 5G (1440-wide screen streamed at 608 px) draws it about 30 % larger than
# the template's size for that width; at ±6 % it scored 0.52 and the reel on the profile went unconfirmed, at
# its own size 0.92 (Charlene Pamela, December 2026).
ICON_SPREAD = {"create": 0.12, "create_round": 0.12, "comment": 0.36}


def find_template(image: np.ndarray, template: np.ndarray, below: float | None = None,
                  spread: float = 0.06, *, frame_width: int | None = None,
                  allow_inverted: bool = False, above: float | None = None) -> Point | None:
    """Find an icon at the frame's scale, between `below` and `above` (frame rows) when given. For a crop,
    pass the uncropped frame width.

    With `allow_inverted`, also match the same shape with opposite foreground and background polarity.
    """
    scale = (frame_width or image.shape[1]) / TEMPLATE_WIDTH
    offset = 0 if below is None else max(0, int(below))
    area = image[offset:] if above is None else image[offset:max(offset, int(above))]
    best_score, best = 0.0, None
    for factor in np.linspace(scale * (1 - spread), scale * (1 + spread), int(round(spread / 0.02)) * 2 + 1):
        small = cv2.resize(template, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
        if area.shape[0] < small.shape[0] or area.shape[1] < small.shape[1]:
            continue
        low, score, inverted_loc, loc = cv2.minMaxLoc(cv2.matchTemplate(area, small, cv2.TM_CCOEFF_NORMED))
        if allow_inverted and -low > score:
            score, loc = -low, inverted_loc
        if score > best_score:
            best_score = score
            best = (loc[0] + small.shape[1] / 2, loc[1] + offset + small.shape[0] / 2)
    return best if best_score >= ICON_THRESHOLD else None


_TIME = re.compile(r"^(just now|(\d+)\s*(m|min|mins|h|hr|hrs|d)\b|yesterday)", re.I)


# Facebook can put a short label before the time on the same line: "AI content · 6m ·".
_AGE_PREFIX_MAX = 24


def post_age_minutes(text: str) -> int | None:
    """Age of a post from its time label: "Just now", "7m", "2h", also after a short label ("AI content ·
    6m"); None when it isn't one."""
    label = text.strip().rstrip("·• ").strip()
    found = _TIME.match(label)
    if not found:
        prefix, sep, rest = max(label.rpartition("·"), label.rpartition("•"), key=lambda part: len(part[0]))
        if not sep or len(prefix.strip()) > _AGE_PREFIX_MAX:
            return None
        found = _TIME.match(rest.strip())
        if not found or found.end() != len(rest.strip()):
            return None
    label = found.group(1).casefold()
    if label == "just now":
        return 0
    if label == "yesterday":
        return 24 * 60
    number, unit = int(found.group(2)), found.group(3).casefold()
    return number if unit.startswith("m") else number * 60 if unit.startswith("h") else number * 24 * 60


# Facebook's logged-out screens. The newer one (Erika Marguerite, December 2026: "Join Facebook", Get started,
# "I already have a profile"; its window is ...loggedout.FbExperimentalLoggedOutBloksActivity) has no "Log in".
LOGGED_OUT_WINDOW = ".loggedout."


def logged_out(lines: list[Line]) -> bool:
    return bool((match(lines, "Log in", exact=True) and match(lines, "Create new account"))
                or (match(lines, "Join Facebook") and match(lines, "I already have a profile")))


# Facebook asks the account to prove who it is. "Confirm identity" came with a Not now under it (Caroline
# Thompson, December 2026, during a reel's upload).
IDENTITY_PROMPTS = ("Confirm your identity", "Confirm identity", "We need to confirm")


def identity_check(lines: list[Line]) -> bool:
    return any(match(lines, text) for text in IDENTITY_PROMPTS)


def checkpoint(lines: list[Line]) -> bool:
    """Facebook stopped the account: a checkpoint, a confirm-identity, a confirm-you're-human or a suspension screen."""
    return identity_check(lines) or any(match(lines, text) for text in (
        "We suspended your account", "Your account has been locked", "account is restricted", "confirm you're human", "confirm that you're human"))


# A location prompt: Android's own permission dialog or Facebook's request to turn location on.
LOCATION_PROMPTS = ("access this device's location", "access your location", "use your location",
                    "use this device's location", "location services", "location access", "turn on location",
                    "location is off", "location permission", "precise location", "location history",
                    "background location", "share your location")
# Its refusing buttons, matched as the whole line. Never anything that allows or turns location on.
LOCATION_DENY = ("Don't allow", "Deny", "Not now", "No thanks", "Cancel", "Skip", "Not Now", "Maybe later")


def location_prompt(lines: list[Line]) -> tuple[str, str, Point | None] | None:
    """A location prompt is always refused: its Don't allow (or Not now, Cancel...) is tapped, or Back when
    no such button reads, which Android and Facebook both take as a refusal."""
    if not any(match(lines, phrase) for phrase in LOCATION_PROMPTS):
        return None
    for wanted in LOCATION_DENY:
        point = match(lines, wanted, whole=True)
        if point:
            return "location prompt", "tap", point
    return "location prompt", "back", None


# The screen Facebook shows after an account switches into a Page (Munthe Tapilatu, December 2026: "Introducing
# Feed specifically for FirstLight Media", "Interact as your Page within a dedicated space…", Skip, Back, Next).
# It can still be up when a later job opens Facebook (DailyVox, December 2026: the post failed on it).
PAGE_INTRO = "Introducing Feed specifically for"
PAGE_INTRO_HINT = "Interact as your Page"
PAGE_INTRO_NAME_BELOW_PX = 120   # 1080-wide px: how far under the heading its second line (the Page) can sit
# The intro's later steps (Maple Valley Report, December 2026: Skip on the first step only moved on to "Choose Who
# You Keep Up With"; Back there went back to the first step, and the run went round the two until it gave up).
PAGE_INTRO_STEPS = ["Choose Who You Keep Up With"]


def intro_skip(lines: list[Line]) -> Point | None:
    """The Skip of a step-by-step intro (Skip at the top, Back and Next at the bottom). Back there only goes
    back a step, so Skip is the way out."""
    if match(lines, "Back", exact=True) and match(lines, "Next", exact=True):
        return match(lines, "Skip", exact=True)
    return None


def page_intro(lines: list[Line], below: float = PAGE_INTRO_NAME_BELOW_PX) -> str | None:
    """The Page named by Facebook's "Introducing Feed specifically for <Page>" screen: "" when the screen
    shows but OCR missed the name, None when it is not on screen."""
    for line in lines:
        if squash(PAGE_INTRO) not in squash(line.text):
            continue
        rest = re.split(r"specifically\s+for", line.text, maxsplit=1, flags=re.IGNORECASE)[-1].strip(" .:")
        if rest and squash(rest) != squash(line.text):
            return rest
        under = sorted((other for other in lines if 0 < other.point[1] - line.point[1] <= below
                        and squash(PAGE_INTRO_HINT) not in squash(other.text)), key=lambda other: other.point[1])
        return under[0].text.strip() if under else ""
    return "" if match(lines, PAGE_INTRO_HINT) else None


# A Page profile's small "Reel" button beside "Live" under its tabs (The Daily Dispatch, December 2026), in place
# of the "Create reel" button: OCR may read the button's icon as a character before the word.
_CHIP = r"^(\S\s+)?{}$"
CHIP_ROW_PX = 40   # 1080-wide px: how far apart the two buttons' centres can sit up and down


def profile_reel_chip(lines: list[Line], row: float = CHIP_ROW_PX) -> Point | None:
    """The profile's "Reel" button, told from the "Reels" tab by its "Live" neighbour on the same row."""
    reel = re.compile(_CHIP.format("Reel"), re.IGNORECASE)
    live = re.compile(_CHIP.format("Live"), re.IGNORECASE)
    for line in lines:
        if reel.match(line.text.strip()) and any(live.match(other.text.strip()) and abs(other.point[1] - line.point[1]) <= row
                                                 for other in lines):
            return line.point
    return None


def interruption(lines: list[Line]) -> tuple[str, str, Point | None] | None:
    """A known pop-up and how to close it: (kind, "tap" or "back", point). Permission prompts are
    answered the privacy-preserving way."""
    location = location_prompt(lines)
    if location:
        return location
    if page_intro(lines) is not None:
        skip = match(lines, "Skip", exact=True)
        return ("page feed intro", "tap", skip) if skip else ("page feed intro", "back", None)
    if any(match(lines, step) for step in PAGE_INTRO_STEPS) and intro_skip(lines):
        return "page feed intro", "tap", intro_skip(lines)
    for wanted in ("Don't allow", "Don’t allow"):
        point = match(lines, wanted)
        if point and (match(lines, "Allow Facebook") or match(lines, "notifications")):
            return "permission prompt", "tap", point
    if match(lines, "reels streak") or match(lines, "View my reels achievements"):
        return "reels streak", "back", None
    # Android's own contact-sharing sheet, raised when two phones come close (phones side by side on a hub).
    # It covers the bottom of the screen, where the app drawer is swiped open.
    if match(lines, "Receive only", exact=True) or match(lines, "Share your contact info"):
        return "contact sharing sheet", "back", None
    # Facebook's sheet over the feed after a login: "Your Meta Account is here" with only "Review account". Back
    # closes it; the account is never reviewed or changed from here.
    if match(lines, "Your Meta Account is") or match(lines, "Choose which profiles are in your Meta Account"):
        return "meta account sheet", "back", None
    point = match(lines, "Not now", exact=True)
    if point:
        return "not now", "tap", point
    return None


# Text that does something other than open its post when tapped.
_NOT_PLAIN_TEXT = re.compile(r"https?://|www\.|[#@]|\b\w+\.(com|net|org|co|io|me)\b", re.IGNORECASE)
READABLE_MIN_CHARS = 30


def readable_lines(lines: list[Line], height: float) -> list[Line]:
    """Lines of a post's own text a person could tap to read it. Only long plain text in the middle of
    the screen, so a tap cannot land on an icon-only Like or Share row; nothing on a screen with an ad."""
    if match(lines, "Sponsored"):
        return []
    return [line for line in lines
            if len(line.text.strip()) >= READABLE_MIN_CHARS and height * 0.25 <= line.point[1] <= height * 0.75
            and not _NOT_PLAIN_TEXT.search(line.text)]


LEFT_UNFINISHED = "Continue editing your last"


def discard_button(lines: list[Line]) -> Point | None:
    """The discard choice of the prompts a half-made post shows: "Discard changes?" or "Continue editing
    your last reel?" or "...post?" (DISCARD), the "finish your post later?" sheet (Discard post) or "Save this
    reel as a draft?" (Discard video)."""
    if match(lines, "Discard changes") or match(lines, LEFT_UNFINISHED):
        point = match(lines, "DISCARD", exact=True) or match(lines, "Discard", exact=True)
        if point:
            return point
    return (match(lines, "Discard post", exact=True) or match(lines, "Discard video", exact=True)
            or match(lines, "Discard draft", exact=True))


# --- the account's own Page header ---------------------------------------------------------------

# A count line has a number: "1.2K followers · 16 following", "500 friends". A tab named Followers has none.
_COUNT_LINE = re.compile(r"\d[\d.,]*\s*[km]?\s+(followers?|following|friends)\b", re.IGNORECASE)
_FRIENDS_LINE = re.compile(r"\d[\d.,]*\s*[km]?\s+friends\b", re.IGNORECASE)
# Lines that can sit right above the count line but are never the Page's name.
_NOT_A_NAME = {"facebook", "posts", "all", "about", "photos", "reels", "createreel", "editprofile",
               "managepage", "professionaldashboard", "seeyouraboutinfo"}
# Facebook's own Page categories: the header can show one between the name and the count line
# ("News & media website"), or after "Page ·". Matched whole, so a name like "Metro News" is kept.
PAGE_CATEGORIES = {squash(category) for category in (
    "News & media website", "Media/news company", "Media", "News personality", "Newspaper", "Magazine",
    "Broadcasting & media production company", "TV channel", "Radio station", "Journalist", "Website",
    "Entertainment website", "Personal blog", "Blogger", "Digital creator", "Video creator", "Public figure",
    "Community", "Interest", "Just for fun", "Product/service", "Education", "Politician", "Political organization",
    "Government organization", "Nonprofit organization", "Sports", "Arts & entertainment")}
_PAGE_PREFIX = re.compile(r"^\s*page\s*[·•.\-]", re.IGNORECASE)


def _not_a_name(text: str) -> bool:
    key = squash(text)
    return key in _NOT_A_NAME or key in PAGE_CATEGORIES or bool(_PAGE_PREFIX.match(text))
NAME_ABOVE_MAX = 170  # 1080-wide px: the name's centre sits this close above its count line's centre
SAME_ROW = 22  # 1080-wide px: OCR pieces of one line ("The" + "Express Desk") are this close in height
MAX_PAGE_NAME = 80


def profile_count_line(lines: list[Line]) -> bool:
    """A profile header's count line is on screen: "1.2K followers", "16 following" or "500 friends"."""
    return any(_COUNT_LINE.search(line.text) for line in lines)


def personal_header(lines: list[Line]) -> bool:
    """A personal profile's header is on screen: its count line names friends ("500 friends")."""
    return any(_FRIENDS_LINE.search(line.text) for line in lines)


def page_header(lines: list[Line], width: float) -> dict | None:
    """The Page's name and follower count from its profile header, or None when no header is on screen
    or it is a personal profile (a friends count). The name is the line right above the count line."""
    scale = width / TEMPLATE_WIDTH
    from skills.account_snapshot import parse_followers
    for count in sorted((line for line in lines if _COUNT_LINE.search(line.text)), key=lambda line: line.point[1]):
        if _FRIENDS_LINE.search(count.text):
            return None  # a personal profile: only Pages are tracked
        followers = parse_followers(count.text)
        above = [line for line in lines if line is not count
                 and 0 < count.point[1] - line.point[1] <= NAME_ABOVE_MAX * scale
                 and 2 <= len(line.text.strip()) <= 60 and re.search(r"[^\W\d_]", line.text)
                 and not _COUNT_LINE.search(line.text) and not _not_a_name(line.text)]
        snapshot: dict = {"kind": "page"}
        if above:
            title = max(above, key=lambda line: line.point[1])
            row = sorted((line for line in above if abs(line.point[1] - title.point[1]) <= SAME_ROW * scale),
                         key=lambda line: line.point[0])
            snapshot["name"] = re.sub(r"\s+", " ", " ".join(line.text.strip() for line in row)).strip()[:MAX_PAGE_NAME]
        if followers is not None:
            snapshot["followers"] = followers
        if "name" in snapshot or "followers" in snapshot:
            return snapshot
    return None
