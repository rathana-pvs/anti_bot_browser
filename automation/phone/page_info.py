"""Fill Page info on a phone: the Page's Edit Page screen, field by field, only where a field is empty.

From the feed: the profile, its Edit profile button, then Facebook's Edit Page screen. An empty field shows
only its grey label ("About you", "Websites, blogs, portfolios", "Email", "Address"); a filled one shows
its value under or in place of that label, and is left alone. A Page still on Facebook's own pictures
(a letter on a flat circle, a grey cover) gets the planned photos; any other picture is kept.

Each field is saved on its own screen, so one that fails does not undo or stop the others. A final pass
reads the screen again and reports, per field: ``filled``, ``already_set``, or ``failed: why``.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Callable, NamedTuple

import cv2
import numpy as np

from backend.services.adb_client import AdbError

from phone.device import KEY_BACK, KEY_ESCAPE, KEY_HOME, PhoneError, media_mime
from engine.page_pictures import default_cover, default_profile_picture
from phone import screen
from phone.flows import AccountBlocked, Flows, StepFailed, asks_camera_roll, blocked_fields
from phone.screen import Line, Point, match, same_screen, squash, texts

EDIT_TITLE = "Edit Page"
EDIT_OPTIONS = (EDIT_TITLE, "Edit Page info", "Edit profile", "Edit")
ORDER = ("bio", "website", "email", "phone", "address", "profile_photo", "cover_photo")
# Each empty field's grey label on Edit Page.
LABELS = {"bio": "About you", "website": "Websites, blogs, portfolios", "email": "Email",
          "phone": "Phone number", "address": "Address"}
EDIT_PAGE_SCROLLS = 10  # swipes from the top of Edit Page to its end
# 1080-wide px under a label where a filled field shows its value; the next row starts about 116 below.
VALUE_BELOW = (15, 85)
GALLERY_CELL = (180, 243)     # the newest photo: x, and its height under the picker's "Gallery" title
OPEN_TRIES = 3
PROFILE_HEADER_SCROLLS = 5
COVER_SHEET = ("Upload photo", "Choose cover photo")
SAVE_WAIT_S = 30
PHOTO_SAVE_WAIT_S = 120  # a photo uploads before Edit Page comes back


def _full(dev, point: Point) -> tuple[float, float]:
    scale = dev.width / 1080
    return point[0] / scale, point[1] / scale


def _lines_whole(lines: list[Line], label: str) -> list[Line]:
    key = squash(label)
    return [line for line in lines if squash(line.text) == key]


def _find_header_icon(image: np.ndarray, template: np.ndarray, bounds: tuple[float, float, float, float],
                      *, allow_inverted: bool = False) -> Point | None:
    height, width = image.shape[:2]
    scale = width / screen.TEMPLATE_WIDTH
    left, top, right, bottom = (round(value * scale) for value in bounds)
    top, bottom = max(0, top), min(height, bottom)
    if bottom <= top:
        return None
    point = screen.find_template(image[top:bottom, left:right], template, spread=0.22, frame_width=width,
                                 allow_inverted=allow_inverted)
    return (left + point[0], top + point[1]) if point else None


def find_profile_pencil(image: np.ndarray, templates: dict[str, np.ndarray],
                        advertise: Point | None) -> Point | None:
    """Find the edit pencil in the toolbar, upper cover corner, or Advertise row."""
    # Some layouts put Facebook's navigation tabs above the Page toolbar.
    regions = [("page_edit_toolbar", (650, 85, 920, 385)),
               ("page_edit_cover", (920, 85, 1080, 385))]
    if advertise:
        row = advertise[1] * screen.TEMPLATE_WIDTH / image.shape[1]
        regions.append(("page_edit_action", (885, row - 50, 1080, row + 50)))
    for name, bounds in regions:
        point = _find_header_icon(image, templates[name], bounds)
        if point:
            return point
    return None


def find_profile_options(image: np.ndarray, templates: dict[str, np.ndarray],
                         advertise: Point | None) -> Point | None:
    """Page options can appear beside Advertise or at the right end of the cover toolbar."""
    if advertise:
        row = advertise[1] * screen.TEMPLATE_WIDTH / image.shape[1]
        point = _find_header_icon(image, templates["page_edit_options"], (920, row - 50, 1080, row + 50))
        if point:
            return point
    return _find_header_icon(image, templates["page_toolbar_options"], (925, 85, 1080, 385), allow_inverted=True)


def city_result(lines: list[Line], city: str, region: str) -> Line | None:
    """Facebook's result for the planned city: "City, Region", top first. Facebook can name a city
    shorter or longer than the plan does ("New York, New York" for New York City), so one name may
    contain the other; the region must match. An exact name wins over a contained one."""
    want_city, want_region = squash(city), squash(region)
    contained = None
    for line in lines:
        place, comma, rest = line.text.partition(",")
        if not comma:
            continue
        name, state = squash(place), squash(rest)
        if want_region and not state.startswith(want_region):
            continue
        if name == want_city:
            return line
        if contained is None and name and (name in want_city or want_city in name):
            contained = line
    return contained


def first_result(lines: list[Line]) -> Line | None:
    """The top "Place, Region" result: taken when none names the planned city (Facebook lists the plan's
    "Washington, District of Columbia" as "Washington D.C., Washington D.C.")."""
    results = [line for line in lines if "," in line.text and squash(line.text.partition(",")[0])]
    return min(results, key=lambda line: line.point[1]) if results else None


class Pictures(NamedTuple):
    """Where Edit Page draws the profile picture, its camera badge, the cover's camera button, and a
    patch of cover clear of both. Found in the screenshot, since Pages lay these out differently (a
    small picture on the left, or a large centred one once the Page has a bio)."""
    centre: Point
    radius: float
    profile_badge: Point
    cover_badge: Point | None
    cover_box: tuple[int, int, int, int]


def find_pictures(image: np.ndarray, top: int, bottom: int) -> Pictures | None:
    """The pictures between Edit Page's title bar (`top`) and its Intro heading (`bottom`), in image px:
    the profile picture is the large circle; the badges are small circles, its own at the picture's
    lower right, the cover's to the right, above the picture's middle."""
    h, w = image.shape[:2]
    top, bottom = max(0, int(top)), min(h, int(bottom))
    if bottom - top < w * 0.3:
        return None
    band = cv2.medianBlur(cv2.cvtColor(image[top:bottom], cv2.COLOR_BGR2GRAY), 5)
    big = None
    for votes in (40, 30):  # strict first: a looser pass can let a smaller circle crowd out the picture
        big = cv2.HoughCircles(band, cv2.HOUGH_GRADIENT, dp=1, minDist=w * 0.2, param1=80, param2=votes,
                               minRadius=int(w * 0.08), maxRadius=int(w * 0.26))
        if big is not None:
            break
    if big is None:
        return None
    cx, cy, r = max(big[0], key=lambda c: c[2])
    cy += top
    small = cv2.HoughCircles(band, cv2.HOUGH_GRADIENT, dp=1, minDist=w * 0.03, param1=80, param2=25,
                             minRadius=int(w * 0.025), maxRadius=int(w * 0.06))
    # The white card's rounded corners also read as circles; a button sits clear of the screen's edges.
    buttons = [(x, y + top, br) for x, y, br in (small[0] if small is not None else [])
               if x - br > w * 0.03 and x + br < w * 0.97]
    expected = (cx + r * 0.72, cy + r * 0.72)
    near = [b for b in buttons if np.hypot(b[0] - expected[0], b[1] - expected[1]) < r * 0.35]
    badge = min(near, key=lambda b: np.hypot(b[0] - expected[0], b[1] - expected[1])) if near else (*expected, 0)
    covers = [b for b in buttons if b[0] > w * 0.75 and b[1] < cy + r * 0.3 and b not in near
              and np.hypot(b[0] - cx, b[1] - cy) > r * 1.1]
    # The card's rounded corners sit lower than the cover's button, at the cover's bottom edge.
    cover = min(covers, key=lambda b: b[1]) if covers else None
    x1 = w * 0.95 if cover is None else min(w * 0.95, cover[0] - cover[2] - w * 0.02)
    y1 = cy - r - h * 0.01
    box = (int(w * 0.05), int(top + h * 0.02), int(x1), int(y1))
    return Pictures((float(cx), float(cy)), float(r), (float(badge[0]), float(badge[1])),
                    None if cover is None else (float(cover[0]), float(cover[1])), box)


class PageEditor:
    save_return_titles = (EDIT_TITLE,)

    def __init__(self, flows: Flows, dry_run: bool = False):
        self.flows = flows
        # A rehearsal: every screen up to Save, then out again without saving anything.
        self.dry_run = dry_run
        self.dev = flows.device
        self.log = flows.log

    # --- getting there ------------------------------------------------------------------------
    async def open(self) -> None:
        """Reach the Page's editor from its profile header."""
        flows, dev = self.flows, self.dev
        lines: list[Line] = []
        reason = ""
        for attempt in range(1, OPEN_TRIES + 1):
            if not self._profile_shown(lines):
                try:
                    await flows.discard_until_feed()
                    await flows.open_profile(select_posts=False)
                except StepFailed as missed:
                    reason = f"could not open the profile: {missed}"
                    self.log(event="page_info", action="reopen profile", attempt=attempt, reason=reason[:160])
                    continue
            button, lines = await self._profile_edit_button()
            if button is None:
                if self._profile_shown(lines):
                    if await self._open_from_page_options(lines):
                        return
                    reason = "edit control missing from the Page header"
                else:
                    reason = "could not reach the Page header"
                self.log(event="page_info", action=reason, attempt=attempt)
                continue
            self.log(event="page_info", action="tap profile edit control", attempt=attempt, point=button)
            await dev.tap(button)
            await dev.settle(timeout=2.0)
            try:
                targets = (EDIT_TITLE, "Edit profile", *COVER_SHEET)
                found, point, lines = await flows.wait_for("edit page", list(targets), whole=targets,
                                                           timeout=20, evidence=False)
            except StepFailed:
                reason = "the edit tap did not open the editor"
                lines = await dev.read()
                continue
            if found == EDIT_TITLE:
                await dev.settle(timeout=2.0)
                return
            if found in COVER_SHEET:
                reason = "the edit tap opened the cover photo menu"
                await dev.key(KEY_BACK)
                await dev.settle(timeout=2.0)
                lines = await dev.read()
            elif point[1] < dev.pt(0, 300)[1] or not self._profile_shown(lines):
                raise StepFailed(f"edit page: this account is a personal profile, not a Page; {texts(lines)}")
            else:
                reason = "the edit tap stayed on the profile header"
        dev.snapshot(f"fail_edit_page_{int(time.time())}")
        raise StepFailed(f"edit page: {reason}; screen shows {texts(lines)}")

    async def _open_from_page_options(self, lines: list[Line]) -> bool:
        dev = self.dev
        advertise = match(lines, "Advertise", whole=True)
        image = dev.judged_image()
        if image is None:
            return False
        options = find_profile_options(image, dev.templates, advertise)
        if options is None:
            return False
        self.log(event="page_info", action="open Page options", point=options)
        await dev.tap(options)
        await dev.settle(timeout=2.0)
        option, point, _ = await self.flows.wait_for("Page options", list(EDIT_OPTIONS), timeout=8, whole=EDIT_OPTIONS)
        self.log(event="page_info", action="choose the edit option", option=option)
        await dev.tap(point)
        await dev.settle(timeout=2.0)
        await self.to_top()
        return True

    def _feed_shown(self, lines: list[Line]) -> bool:
        top = [line for line in lines if line.point[1] < self.dev.pt(0, 300)[1]]
        return bool(screen.feed_bar(top) or match(top, "facebook", whole=True))

    def _profile_shown(self, lines: list[Line]) -> bool:
        return not self._feed_shown(lines) and bool(
            screen.page_header(lines, self.dev.width) or match(lines, "Business Dashboard", whole=True)
            or (match(lines, "friends") and match(lines, "Edit profile", whole=True))
        )

    async def _profile_edit_button(self) -> tuple[Point | None, list[Line]]:
        """Look for a control while scrolling the profile back to its cover."""
        dev = self.dev
        await dev.settle(timeout=2.0)
        lines = await dev.read()
        for swipe in range(PROFILE_HEADER_SCROLLS + 1):
            self.flows.check_account(lines)
            if self._feed_shown(lines):
                return None, lines
            if self._profile_shown(lines):
                button = match(lines, "Edit profile", whole=True)
                if button:
                    return button, lines
                image = dev.judged_image()
                if image is not None:
                    button = find_profile_pencil(image, dev.templates, match(lines, "Advertise", whole=True))
                    if button:
                        return button, lines
            if swipe == PROFILE_HEADER_SCROLLS:
                break
            await self.flows.scroll(dev.pt(540, 800), dev.pt(540, 2000))
            await dev.settle(timeout=1.5)
            after = await dev.read()
            if same_screen(lines, after):
                return None, after
            lines = after
        return None, lines

    async def on_edit_page(self) -> bool:
        return bool(self._edit_page_title(await self.dev.read()))

    def _edit_page_title(self, lines: list[Line]) -> Point | None:
        toolbar = [line for line in lines if line.point[1] < self.dev.pt(0, 300)[1]]
        return match(toolbar, EDIT_TITLE, whole=True)

    def _editor_top_shown(self, lines: list[Line]) -> bool:
        if not self._edit_page_title(lines):
            return False
        photo = match(lines, "Profile picture", whole=True)
        return bool(match(lines, "Intro", whole=True) or (photo and photo[1] < self.dev.pt(0, 420)[1]))

    async def back_to_edit_page(self) -> None:
        """After a field that failed: Back out of its screen, past Exit without saving, to Edit Page."""
        dev = self.dev
        for _ in range(4):
            lines = await dev.read()
            if self._edit_page_title(lines):
                return
            leave = match(lines, "Exit", exact=True) or match(lines, "Discard", exact=True)
            if leave and (match(lines, "without saving") or match(lines, "Discard changes")):
                await dev.tap(leave)
            else:
                await dev.key(KEY_BACK)
            await dev.settle(timeout=2.0)
        self.log(event="page_info", action="reopen edit page")
        await self.open()

    async def to_top(self) -> list[Line]:
        dev = self.dev
        lines: list[Line] = []
        for _ in range(5):
            lines = await dev.read()
            if self._editor_top_shown(lines):
                return lines
            await self.flows.scroll(dev.pt(540, 700), dev.pt(540, 1900))
            await dev.settle(timeout=1.5)
        raise StepFailed(f"edit page: could not reach its top; {texts(lines)}")

    async def find_row(self, label: str) -> tuple[Line, list[Line]] | None:
        """The label's line, scrolled onto the screen, or None when Edit Page has no such label.

        The search starts where Edit Page already is and goes down: fields are filled in page order, so
        the next one is usually below. Only when it reaches the end without the label does it go back to
        the top and search the whole page once."""
        lines = await self.dev.read()
        if self._edit_page_title(lines):
            found = await self._search_down(label, lines)
            if found or self._editor_top_shown(lines):
                return found  # searched from the top already: the label is not on Edit Page
            self.log(event="page_info", action="row not below, from the top", label=label)
        return await self._search_down(label, await self.to_top())

    async def _search_down(self, label: str, lines: list[Line]) -> tuple[Line, list[Line]] | None:
        dev = self.dev
        top, bottom = dev.pt(0, 260)[1], dev.pt(0, 2150)[1]
        for _ in range(EDIT_PAGE_SCROLLS):
            found = [line for line in _lines_whole(lines, label) if top < line.point[1] < bottom]
            if found:
                return found[0], lines
            await self.flows.scroll(dev.pt(540, 1800), dev.pt(540, 1000), duration=0.6)
            await dev.settle(timeout=1.5)
            after = await dev.read()
            if same_screen(lines, after):
                return None
            lines = after
        return None

    async def survey(self) -> set[str]:
        """One pass from the top of Edit Page to its end: the text fields whose grey label still shows
        with nothing under it, i.e. the empty ones. A filled field shows its value instead of its label,
        so a field not seen here needs no search of its own."""
        dev = self.dev
        top, bottom = dev.pt(0, 260)[1], dev.pt(0, 2150)[1]
        empty: set[str] = set()
        lines = await self.to_top()
        for _ in range(EDIT_PAGE_SCROLLS):
            for field, label in LABELS.items():
                for line in _lines_whole(lines, label):
                    if top < line.point[1] < bottom and not self.has_value(line, lines):
                        empty.add(field)
            await self.flows.scroll(dev.pt(540, 1800), dev.pt(540, 1000), duration=0.6)
            await dev.settle(timeout=1.5)
            after = await dev.read()
            if same_screen(lines, after):
                break
            lines = after
        return empty

    def has_value(self, label: Line, lines: list[Line]) -> bool:
        """A line right under the label: the field's value. An empty field has the next row there instead."""
        dev = self.dev
        low, high = dev.pt(0, VALUE_BELOW[0])[1], dev.pt(0, VALUE_BELOW[1])[1]
        return any(low < line.point[1] - label.point[1] < high and line.point[0] > dev.pt(100, 0)[0]
                   for line in lines if line is not label)

    async def empty_row(self, field: str) -> Line | None:
        """The field's label when the field is empty; None when it already has a value."""
        found = await self.find_row(LABELS[field])
        if not found:
            return None
        label, lines = found
        if self.has_value(label, lines):
            return None
        return label

    # --- saving -------------------------------------------------------------------------------
    async def save(self, wait: float = SAVE_WAIT_S) -> None:
        flows, dev = self.flows, self.dev
        if await asyncio.to_thread(dev.keyboard_shown):
            await dev.key(KEY_ESCAPE)
            await dev.settle(timeout=1.0)
        _, button, _ = await flows.wait_for("save", ["Save", "SAVE"], exact=True, timeout=10)
        if self.dry_run:
            self.log(event="page_info", action="dry run: not saving")
            await self.back_to_edit_page()
            raise DryRun()
        await dev.tap(button)
        titles = self.save_return_titles
        await flows.wait_for("saved", list(titles), whole=titles, timeout=wait)
        await dev.settle(timeout=2.0)

    async def type_into(self, point: Point, text: str, kind: str) -> None:
        await self.dev.tap(point)
        await self.flows._wait_for_keyboard()
        await self.flows._enter_text(text, kind)

    # --- the fields ---------------------------------------------------------------------------
    async def fill_bio(self, bio: str) -> str:
        row = await self.empty_row("bio")
        if not row:
            return "already_set"
        await self.dev.tap(row.point)
        found, field, _ = await self.flows.wait_for("bio editor", ["Introduce yourself", "Describe yourself", "Add a bio"],
                                                   timeout=15)
        if found == "Add a bio":
            raise StepFailed("bio editor: the field is not empty")
        await self.type_into(field, bio, "bio")
        await self.save()
        return "filled"

    async def fill_website(self, website: str) -> str:
        row = await self.empty_row("website")
        if not row:
            return "already_set"
        flows, dev = self.flows, self.dev
        await dev.tap(row.point)
        _, _, lines = await flows.wait_for("link editor", ["Add a link"], timeout=15)
        field = next(iter(_lines_whole(lines, "Link")), None)
        if not field:
            raise StepFailed(f"link editor: no Link field; {texts(lines)}")
        await self.type_into(field.point, website, "website")
        await dev.key(KEY_ESCAPE)
        _, nxt, _ = await flows.wait_for("link next", ["Next"], exact=True, timeout=10)
        await dev.tap(nxt)
        await flows.wait_for("links", ["Add"], whole=("Add",), timeout=15)
        await self.save()
        return "filled"

    async def fill_email(self, email: str) -> str:
        row = await self.empty_row("email")
        if not row:
            return "already_set"
        flows, dev = self.flows, self.dev
        await dev.tap(row.point)
        await flows.wait_for("email editor", ["Add email address", "This email will display"], timeout=15)
        # The editor opens on grey placeholders and draws its field a moment later.
        fields: list[Line] = []
        deadline = dev.now() + 15
        while not fields and dev.now() < deadline:
            await dev.settle(timeout=1.5)
            lines = await dev.read()
            fields = [line for line in _lines_whole(lines, "Email") if line.point[1] > dev.pt(0, 200)[1]]
        if not fields:
            raise StepFailed(f"email editor: no Email field; {texts(lines)}")
        await self.type_into(max(fields, key=lambda line: line.point[1]).point, email, "email")
        await self.save()
        return "filled"

    async def fill_phone(self, phone: str) -> str:
        """Contact info's Phone number: one field and Save. Facebook says the number only shows on the
        Page; should it ask for a code instead of returning to Edit Page, the phone is left unsaved."""
        row = await self.empty_row("phone")
        if not row:
            return "already_set"
        flows, dev = self.flows, self.dev
        await dev.tap(row.point)
        await flows.wait_for("phone editor", ["This number will display"], timeout=15)
        fields: list[Line] = []
        deadline = dev.now() + 15
        while not fields and dev.now() < deadline:
            await dev.settle(timeout=1.0)
            lines = await dev.read()
            fields = [line for line in lines if squash(line.text) in ("phonenumber", "phone")
                      and line.point[1] > dev.pt(0, 200)[1]]
        if not fields:
            raise StepFailed(f"phone editor: no Phone number field; {texts(lines)}")
        await self.type_into(fields[0].point, phone, "phone")
        try:
            await self.save()
        except StepFailed as stuck:
            if self.dry_run or "saved:" not in str(stuck):
                raise
            raise StepFailed(f"needs verification: Facebook did not take the phone after Save; {str(stuck)[:160]}") from None
        return "filled"

    async def fill_address(self, address: dict) -> str:
        row = await self.empty_row("address")
        if not row:
            return "already_set"
        flows, dev = self.flows, self.dev
        await dev.tap(row.point)
        _, _, lines = await flows.wait_for("address editor", ["ZIP"], exact=True, timeout=15)
        street = [line for line in _lines_whole(lines, "Address") if line.point[1] > dev.pt(0, 260)[1]]
        if not street:
            raise StepFailed(f"address editor: no empty Address field; {texts(lines)}")
        await self.type_into(street[0].point, address["street"], "street")
        await dev.key(KEY_ESCAPE)
        await dev.settle(timeout=1.0)
        _, city, _ = await flows.wait_for("city field", ["City"], whole=("City",), timeout=10)
        await dev.tap(city)
        _, search, _ = await flows.wait_for("city search", ["Search cities"], timeout=15)
        if not await asyncio.to_thread(dev.keyboard_shown):
            await dev.tap(search)
            await flows._wait_for_keyboard()
        # The city alone can list only other states' towns of that name (Trenton: Michigan, Georgia, ...).
        region = address.get("region") or ""
        await flows._enter_text(f"{address['city']}, {region}" if region else address["city"], "city")
        deadline = dev.now() + 15
        choice = None
        fallback, shown = None, None
        while dev.now() < deadline and not choice:
            await dev.settle(timeout=1.5)
            lines = await dev.read()
            # The search box itself now reads "City, Region" too: only a result below it counts.
            below = max(search[1], dev.pt(0, 300)[1]) + dev.pt(0, 60)[1]
            results = [line for line in lines if line.point[1] > below]
            choice = city_result(results, address["city"], region)
            if choice is None:
                # No result names the city: the top one, once the list has stopped changing (an
                # earlier read can still show results for part of the typed text).
                # Only the "Place, Region" titles: OCR of the keyboard below them differs from read to read.
                listed = [line.text for line in results if "," in line.text]
                top = first_result(results)
                fallback = top or fallback  # also taken when the 15 s run out with results showing
                if top is not None and listed == shown:
                    break
                shown = listed
        if not choice and fallback is not None:
            self.log(event="page_info", action="no result names the city; the first one",
                     planned=f"{address['city']}, {region}", chosen=fallback.text)
            choice = fallback
        if not choice:
            raise StepFailed(f"city search: no result for {address['city']}, {address.get('region')} among {texts(lines)}")
        await dev.tap(choice.point)
        _, _, lines = await flows.wait_for("address editor", ["ZIP"], exact=True, timeout=15)
        if address.get("zip"):
            zip_field = next(iter(_lines_whole(lines, "ZIP")), None)
            await self.type_into(zip_field.point, address["zip"], "zip")
        await self.save()
        return "filled"

    async def _picture_state(self, scroll: bool = True) -> tuple[Pictures, np.ndarray]:
        """The pictures at the top of Edit Page. `scroll=False` looks again where it already is, for a
        second look with no tap since the first (which left the whole top in view)."""
        dev = self.dev
        lines = await dev.read()
        if scroll or not self._editor_top_shown(lines):
            lines = await self._to_pictures()
        intro = next(iter(_lines_whole(lines, "Intro")))
        title = self._edit_page_title(lines)
        image = dev.judged_image()
        if image is None:
            raise StepFailed("edit page: no picture of the screen")
        top = (title[1] if title else dev.pt(0, 186)[1]) + dev.pt(0, 60)[1]
        pictures = find_pictures(image, top, intro.point[1] - dev.pt(0, 40)[1])
        if pictures is None:
            self.dev.snapshot(f"page_info_no_pictures_{int(time.time())}")
            raise StepFailed("edit page: could not find the profile picture above Intro")
        return pictures, image

    async def _to_pictures(self) -> list[Line]:
        lines = await self.to_top()
        dev = self.dev
        # Intro in view is not the very top: the pictures can still be half scrolled away.
        for _ in range(3):
            await self.flows.scroll(dev.pt(540, 700), dev.pt(540, 1900))
            await dev.settle(timeout=1.5)
            after = await dev.read()
            moved = not same_screen(lines, after)
            lines = after
            if not moved:
                break
        return lines

    @staticmethod
    def _default_profile(pictures: Pictures, image: np.ndarray) -> bool:
        return default_profile_picture(image, pictures.centre, pictures.radius * 0.9)

    async def _pick_newest(self, kind: str) -> None:
        """In Facebook's photo picker: past its camera roll consent, then the newest photo (this run's)."""
        flows, dev = self.flows, self.dev
        found, point, lines = await flows.wait_for(f"{kind} picker", ["Gallery", "Allow access", "Allow Facebook to access"],
                                                   timeout=20)
        for _ in range(2):
            if found == "Gallery" and not asks_camera_roll(lines):
                break
            allow = match(lines, "Allow", exact=True) or match(lines, "Allow access", exact=True)
            if not allow:
                raise StepFailed(f"{kind} picker: camera roll consent without an Allow button; {texts(lines)}")
            self.log(event="interruption", kind="camera roll consent", answer="Allow")
            await dev.tap(allow)
            found, point, lines = await flows.wait_for(f"{kind} picker", ["Gallery", "Allow"], timeout=15)
        await dev.settle(timeout=2.0)  # the grid draws after its title
        await dev.tap(dev.pt(GALLERY_CELL[0], _full(dev, point)[1] + GALLERY_CELL[1]))

    async def fill_profile_photo(self, path: str, media: list[str]) -> str:
        flows, dev = self.flows, self.dev
        pictures, image = await self._picture_state()
        if not self._default_profile(pictures, image):
            return "already_set"
        await dev.settle(timeout=3.0)  # a picture still loading looks flat: judge it again once it has drawn
        pictures, image = await self._picture_state(scroll=False)
        if not self._default_profile(pictures, image):
            return "already_set"
        return await self._fill_profile_from(pictures.profile_badge, path, media)

    async def _fill_profile_from(self, control: Point, path: str, media: list[str]) -> str:
        flows, dev = self.flows, self.dev
        media.append(await asyncio.to_thread(dev.put_media, path, _media_name(path)))
        await dev.tap(control)
        found, point, _ = await flows.wait_for("profile picture", ["Choose profile picture", "Gallery"], timeout=15)
        if found != "Gallery":
            await dev.tap(point)
        await self._pick_newest("profile picture")
        await flows.wait_for("profile picture preview", ["Preview"], timeout=20)
        await dev.settle(timeout=2.0)
        dev.snapshot("page_info_profile_preview")
        await self.save(PHOTO_SAVE_WAIT_S)
        await dev.settle(timeout=3.0)
        dev.snapshot("page_info_profile_saved")
        return "filled"

    async def fill_cover_photo(self, path: str, media: list[str]) -> str:
        flows, dev = self.flows, self.dev
        pictures, image = await self._picture_state()
        if not default_cover(image, pictures.cover_box):
            return "already_set"
        await dev.settle(timeout=3.0)  # a cover still loading is plain grey too: judge it again
        pictures, image = await self._picture_state(scroll=False)
        if not default_cover(image, pictures.cover_box):
            return "already_set"
        if pictures.cover_badge is None:
            raise StepFailed("edit page: no camera button on the cover")
        return await self._fill_cover_from(pictures.cover_badge, path, media)

    async def _fill_cover_from(self, control: Point, path: str, media: list[str]) -> str:
        flows, dev = self.flows, self.dev
        media.append(await asyncio.to_thread(dev.put_media, path, _media_name(path)))
        await dev.tap(control)
        found, point, _ = await flows.wait_for("cover photo", ["Gallery", "Upload photo", "Choose cover photo", "Select photo"],
                                               timeout=15)
        if found != "Gallery":
            await dev.tap(point)
        await self._pick_newest("cover photo")
        await flows.wait_for("cover photo preview", ["Drag to adjust", "SAVE", "Save"], timeout=20)
        await self.save(PHOTO_SAVE_WAIT_S)
        return "filled"

    async def still_empty(self, field: str, scroll: bool = True) -> bool:
        if field in LABELS:
            return await self.empty_row(field) is not None
        pictures, image = await self._picture_state(scroll)
        if field == "profile_photo":
            return self._default_profile(pictures, image)
        return default_cover(image, pictures.cover_box)


class DryRun(Exception):
    """Raised instead of saving in a rehearsal; the field counts as "would_fill"."""


def _media_name(path: str) -> str:
    return f"page_{uuid.uuid4().hex[:12]}{'.png' if media_mime(path) == 'image/png' else '.jpg'}"


async def run_page_info(device, values: dict, log: Callable[..., None], dry_run: bool = False) -> dict:
    """Fills each field in `values` that is still empty on the Page. `completed` once Edit Page was
    reached, whatever each field's outcome; `blocked` when the account needs review. A `dry_run` goes
    through every screen but saves nothing, and reports "would_fill" for the fields it would fill."""
    flows = Flows(device, log)
    editor = PageEditor(flows, dry_run)
    result: dict = {"status": "failed", "stage": "open", "fields": {}}
    media: list[str] = []
    begun = device.now()
    try:
        await flows.open_feed()
        result["stage"] = "edit page"
        await editor.open()
        editor_top = await editor.to_top()
        if not match(editor_top, "Intro", whole=True):
            raise StepFailed("Edit Page opened in the separate Profile picture, Bio, and Details layout.")
        result["stage"] = "fill"
        wanted = [field for field in ORDER if field in values]
        empty = await editor.survey() if any(field in LABELS for field in wanted) else set()
        log(event="page_info", action="survey", empty=",".join(sorted(empty)) or "none")
        for field in wanted:
            if field in LABELS and field not in empty:
                result["fields"][field] = "already_set"
                log(event="page_info", field=field, outcome="already_set")
                continue
            log(event="page_info", field=field, action="start")
            try:
                if field == "bio":
                    outcome = await editor.fill_bio(values["bio"])
                elif field == "website":
                    outcome = await editor.fill_website(values["website"])
                elif field == "email":
                    outcome = await editor.fill_email(values["email"])
                elif field == "phone":
                    outcome = await editor.fill_phone(values["phone"])
                elif field == "address":
                    outcome = await editor.fill_address(values["address"])
                elif field == "profile_photo":
                    outcome = await editor.fill_profile_photo(values["profile_photo"], media)
                else:
                    outcome = await editor.fill_cover_photo(values["cover_photo"], media)
            except DryRun:
                outcome = "would_fill"
            except AccountBlocked:
                raise
            except (StepFailed, PhoneError, AdbError) as failure:
                outcome = f"failed: {str(failure)[:200]}"
                device.snapshot(f"page_info_{field}_{int(time.time())}")
                await editor.back_to_edit_page()
            result["fields"][field] = outcome
            log(event="page_info", field=field, outcome=outcome[:120])
        result["stage"] = "verify"
        saved = [field for field, outcome in result["fields"].items() if outcome == "filled"]
        still = await editor.survey() if any(field in LABELS for field in saved) else set()
        looked = False  # the second photo is judged where the first one left Edit Page: no tap between
        for field in saved:
            if field not in LABELS:
                empty_now = await editor.still_empty(field, scroll=not looked)
                looked = True
            else:
                empty_now = field in still
            if empty_now:
                result["fields"][field] = "failed: still empty after saving"
                log(event="page_info", field=field, outcome="still empty after saving")
        device.snapshot("page_info_done")
        result["status"] = "completed"
    except AccountBlocked as blocked:
        result.update(status="blocked", reason=str(blocked), **blocked_fields(blocked))
    except Exception as failure:
        result["reason"] = f"{type(failure).__name__}: {failure}"[:400]
        device.snapshot(f"page_info_failed_{int(time.time())}")
    finally:
        await device.sleep(3)  # a saved photo may still be leaving the phone
        for uri in media:
            try:
                await asyncio.to_thread(device.delete_media, uri)
            except (PhoneError, AdbError) as error:
                log(event="media_not_removed", reason=str(error)[:200], uri=uri)
        result["seconds"] = round(device.now() - begun)
        log(event=result["status"], stage=result["stage"], reason=result.get("reason"))
        try:
            for _ in range(3):  # Edit Page, then the profile, then the feed
                await device.key(KEY_BACK)
                await device.sleep(0.8)
            await device.key(KEY_HOME)
        except Exception as error:
            log(event="home_failed", reason=str(error)[:200])
    return result
