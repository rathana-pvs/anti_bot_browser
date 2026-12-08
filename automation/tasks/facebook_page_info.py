"""Fill Page info in a browser container: the Page's About sections on facebook.com, only where empty.

The Page's Edit button opens its About tab, and each section has an address of its own
(``sk=about``, ``sk=directory_contact_info``...). An empty field shows a grey label in the row
under its section heading ("About you" under Bio, "Phone number" under Phone); a filled one
shows its value there instead. Clicking an empty row opens its editor in place, with Cancel and
Save. Photos are set on the profile itself: "Add cover photo" while there is no cover, and the
picture's menu while it is still Facebook's letter avatar. Photo files come in through the shared
media folder and the browser's file chooser.

A dry run goes through every editor and clicks Cancel instead of Save. Each field reports
``filled``, ``already_set``, ``would_fill`` or ``failed: why``.
"""

from __future__ import annotations

import re
import time

import cv2
import numpy as np

from engine.page_pictures import default_profile_picture
from tasks.base_task import BaseTask

PROFILE_URL = "https://www.facebook.com/me"
ORDER = ("bio", "website", "email", "phone", "address", "profile_photo", "cover_photo")
# Section address, heading, and the grey label an empty row shows under it.
SECTIONS = {
    "bio": ("about", "Bio", "About you"),
    "email": ("directory_contact_info", "Email", "Email"),
    "phone": ("directory_contact_info", "Phone", "Phone number"),
    "address": ("directory_basic_info", "Address", "Address"),
    "website": ("directory_links", "Links", None),
}
# What the opened editor shows in its field before anything is typed.
# Fields whose editor can be open already when the section shows (the Intro's "Edit bio" box).
# Not email: its placeholder "Email" is also the caption under a saved address.
OPENS_INLINE = ("bio",)
PLACEHOLDERS = {"bio": "Introduce yourself", "email": "Email", "phone": "Phone number"}
ROW_INDENT = 15        # px: a row's text sits right of its heading's (after the row icon); centres compared,
                       # since OCR can read the row's icon into its text
ROW_BELOW = (20, 130)  # px under the heading where its first row sits
SECTION_WAIT_S = 4.0
EDITOR_WAIT_S = 10.0
SAVE_WAIT_S = 20.0
PHOTO_SAVE_WAIT_S = 90.0
DOMAIN = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,24}(?:/\S*)?", re.IGNORECASE)


class StepFailed(Exception):
    pass


class DryRun(Exception):
    """Raised at a Save button in a rehearsal; the field counts as "would_fill"."""


def section_url(profile_url: str, section: str) -> str:
    """The Page's About section: profile.php?id=N&sk=... or /name?sk=..."""
    base = re.sub(r"[?&]sk=[^&]*", "", profile_url.split("#")[0])
    if "profile.php" in base:
        page_id = re.search(r"[?&]id=(\d+)", base)
        base = f"https://www.facebook.com/profile.php?id={page_id.group(1)}" if page_id else base
        return f"{base}&sk={section}"
    return f"{base.split('?')[0].rstrip('/')}?sk={section}"


def _left(item: dict) -> float:
    return item["bounds"][0]


def _norm(text: str) -> str:
    return " ".join(str(text).split()).casefold()


PANEL_LEFT = 0.42  # of the screen width: the About tab's right-hand panel; its left menu has
                   # items of the same names ("Links", "Details") that draw before the panel does


def heading_of(items: list[dict], heading: str, min_x: float = 0) -> dict | None:
    """The section heading: the topmost line reading exactly `heading` in the right-hand panel."""
    found = [item for item in items if _norm(item["text"]) == _norm(heading) and item["center"][0] > min_x]
    return min(found, key=lambda item: (item["center"][1], _left(item))) if found else None


def empty_row(items: list[dict], heading: str, label: str, min_x: float = 0) -> dict | None:
    """The grey label of the row under `heading` when it is empty: indented past the heading,
    just below it. A filled row shows its value there instead."""
    head = heading_of(items, heading, min_x)
    if head is None:
        return None
    top = head["center"][1]
    for item in items:
        if (item is not head and _norm(item["text"]) == _norm(label)
                and item["center"][0] > head["center"][0] + ROW_INDENT
                and ROW_BELOW[0] < item["center"][1] - top < ROW_BELOW[1]
                and not _value_above(items, head, item)):
            return item
    return None


def _value_above(items: list[dict], head: dict, label: dict) -> bool:
    """A filled row shows its value with the label as a small caption under it ("news@x.com" over
    "Email"); an empty row has nothing between its heading and its label."""
    return any(item is not head and item is not label
               and head["center"][1] + 10 < item["center"][1] < label["center"][1] - 8
               and abs(_left(item) - _left(label)) < 60
               for item in items)


# The About tab's menu item for each section (left of the panel).
MENU = {
    "about": "Intro",
    "directory_basic_info": "Details",
    "directory_links": "Links",
    "directory_contact_info": "Contact info",  # below the fold, under Travel
}


def menu_item(items: list[dict], label: str, panel_x: float) -> dict | None:
    """The About menu's item: left of the panel, below the "About" menu title."""
    # The menu's title, with its first item "Intro" right under it; the profile's "About" tab
    # sits over cards of the same names ("Details", "Links") and has no "Intro" under it.
    intros = [item for item in items if _norm(item["text"]) == "intro" and item["center"][0] < panel_x]
    title = [item for item in items if _norm(item["text"]) == "about" and item["center"][0] < panel_x
             and any(0 < intro["center"][1] - item["center"][1] < 70 and abs(_left(intro) - _left(item)) < 40
                     for intro in intros)]
    if not title:
        return None
    top = min(title, key=lambda item: item["center"][1])["center"][1]
    found = [item for item in items if _norm(item["text"]) == _norm(label)
             and item["center"][0] < panel_x and item["center"][1] > top]
    return min(found, key=lambda item: item["center"][1]) if found else None


def menu_column_item(items: list[dict], label: str, panel_x: float) -> dict | None:
    """An About menu item after scrolling, once the menu's title has gone off the top: between
    the page's left panel and the section panel."""
    found = [item for item in items if _norm(item["text"]) == _norm(label) and 360 < item["center"][0] < panel_x]
    return min(found, key=lambda item: item["center"][1]) if found else None


def about_tab(items: list[dict], panel_x: float) -> dict | None:
    """The profile's "About" tab, in the tab row beside "All" and "Reels"."""
    rows = {round(item["center"][1] / 10) for item in items if _norm(item["text"]) in ("reels", "photos", "followers")}
    found = [item for item in items if _norm(item["text"]) == "about" and item["center"][0] > 360
             and round(item["center"][1] / 10) in rows | {r - 1 for r in rows} | {r + 1 for r in rows}]
    return found[0] if found else None


def open_editor(items: list[dict], head: dict, placeholder: str, panel_x: float) -> dict | None:
    """An editor box already open under the heading and still empty: its placeholder with no text
    under it. A filled box keeps the placeholder as a small label above its text."""
    found = [item for item in items if _norm(item["text"]) == _norm(placeholder) and item["center"][0] > panel_x
             and ROW_BELOW[0] < item["center"][1] - head["center"][1] < 260
             and not any(other is not item and 0 < other["center"][1] - item["center"][1] < 40
                         and abs(_left(other) - _left(item)) < 40 for other in items)]
    return min(found, key=lambda item: item["center"][1]) if found else None


PENCIL_X = 1682 / 1920  # of the screen width: a filled row's edit pencil, at the panel's right edge
NOT_VALUES = {"public", "edit bio", "only me", "friends", "mobile", "email", "add bio", "introduce yourself"}


def row_value(items: list[dict], head: dict, panel_x: float, field: str) -> dict | None:
    """A filled row's value: the first line under the heading, past its icon, that is not a
    caption or the audience button. The bio can sit lower, under "Public" and "Edit bio"."""
    reach = 260 if field in OPENS_INLINE else ROW_BELOW[1]
    found = [item for item in items if item is not head and item["center"][0] > panel_x
             and item["center"][0] > head["center"][0] + ROW_INDENT
             and ROW_BELOW[0] < item["center"][1] - head["center"][1] < reach
             and _norm(item["text"]) not in NOT_VALUES and item["center"][0] < PENCIL_X * panel_x / PANEL_LEFT - 40]
    return min(found, key=lambda item: item["center"][1]) if found else None


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def same_value(field: str, shown: str, wanted: str) -> bool:
    """Whether the Page already shows `wanted`: phones by their last ten digits, the bio by its
    first line (a long bio wraps onto several), others exactly, ignoring case and spaces."""
    if field == "phone":
        return len(_digits(shown)) >= 7 and _digits(wanted)[-10:].endswith(_digits(shown)[-10:])
    a, b = _norm(shown), _norm(wanted)
    if field == "bio":
        return a == b or (len(a) >= 20 and _close(a.rstrip(".…"), b[:len(a)]))
    return a == b


def _close(a: str, b: str) -> bool:
    """Small OCR misreads ("Yr daiy surc" for "Your daily source") still count as the same text."""
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def editor_value(items: list[dict], head: dict, old: str, field: str) -> dict | None:
    """The editor's input, still showing the old value."""
    def matches(item):
        if field == "phone":
            return len(_digits(item["text"])) >= 7 and _digits(old).endswith(_digits(item["text"])[-7:])
        if field == "bio":
            # A long bio wraps at other points in the editor than on the page: match its start.
            a, b = _norm(item["text"]), _norm(old)
            return len(a) >= 15 and len(b) >= 15 and _close(a[:30], b[:30])
        return _norm(item["text"]) == _norm(old)
    if field in PLACEHOLDERS and field in OPENS_INLINE:
        # The bio box: the line just under its "Introduce yourself" label.
        labels = [item for item in items if _norm(item["text"]) == _norm(PLACEHOLDERS[field])
                  and item["center"][1] > head["center"][1]]
        for label in labels:
            under = [item for item in items if item is not label and 0 < item["center"][1] - label["center"][1] < 40
                     and abs(_left(item) - _left(label)) < 40]
            if under:
                return min(under, key=lambda item: item["center"][1])
    found = [item for item in items if matches(item) and item["center"][1] > head["center"][1]]
    if field == "bio":  # the editor's first line, not the page's own copy above it
        return min(found, key=lambda item: item["center"][1]) if found else None
    return max(found, key=lambda item: item["center"][1]) if found else None


def cover_button(items: list[dict], name: dict, label: str = "Add cover photo") -> dict | None:
    """The "Add cover photo" button on the cover band, above the Page's name. The "Finish setting
    up your Page" card in the feed below has an "Add cover photo" line too, and it lingers after a
    cover is set."""
    found = [item for item in items if _norm(item["text"]) == _norm(label)
             and item["center"][1] < name["center"][1]]
    return found[0] if found else None


def has_link(items: list[dict], heading: dict) -> bool:
    """A link row (a web address) under the Links heading."""
    return any(DOMAIN.search(item["text"].strip()) and item["center"][0] > heading["center"][0] + ROW_INDENT
               and item["center"][1] > heading["center"][1] for item in items)


def national_number(phone: str) -> str:
    """The editor has its own US+1 picker: the number without its +1."""
    digits = re.sub(r"\D", "", phone)
    if phone.strip().startswith("+1") and len(digits) == 11:
        digits = digits[1:]
    return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}" if len(digits) == 10 else phone


def find_profile_circle(image: np.ndarray, name: dict) -> tuple[tuple[float, float], float] | None:
    """The profile picture: the large circle just left of the Page's name."""
    x1, y1 = int(_left(name)), int(name["center"][1])
    top, bottom = max(0, y1 - 200), min(image.shape[0], y1 + 200)
    left, right = max(0, x1 - 320), x1
    band = cv2.medianBlur(cv2.cvtColor(image[top:bottom, left:right], cv2.COLOR_BGR2GRAY), 5)
    for votes in (40, 30):
        circles = cv2.HoughCircles(band, cv2.HOUGH_GRADIENT, dp=1, minDist=60, param1=80, param2=votes,
                                   minRadius=55, maxRadius=130)
        if circles is not None:
            cx, cy, r = max(circles[0], key=lambda c: c[2])
            return (float(cx + left), float(cy + top)), float(r)
    return None


class FacebookPageInfoTask(BaseTask):
    def __init__(self, profile_id: str, values: dict, dry_run: bool = False):
        super().__init__(profile_id)
        self.values = values
        self.dry_run = dry_run
        # Replace fields already on the Page with the plan's values (off: fill only empty ones).
        self.overwrite = values.get("overwrite") is True
        self.profile_url = ""

    # --- reading ------------------------------------------------------------------------------
    def items(self, screen=None) -> list[dict]:
        screen = self.client.screenshot() if screen is None else screen
        self._screen = screen
        return self.vision.read_text(screen, min_confidence=0.4)

    def wait_for(self, labels: tuple[str, ...], timeout: float, exact: bool = True) -> tuple[dict, list[dict]]:
        wanted = tuple(_norm(label) for label in labels)
        deadline = time.time() + timeout
        items: list[dict] = []
        while time.time() < deadline:
            items = self.items()
            for item in items:
                text = _norm(item["text"])
                if (text in wanted) if exact else any(label in text for label in wanted):
                    return item, items
            time.sleep(1.0)
        raise StepFailed(f"none of {list(labels)} appeared; screen shows {[i['text'] for i in items][:25]}")

    def click(self, item_or_point) -> None:
        x, y = item_or_point["center"] if isinstance(item_or_point, dict) else item_or_point
        self.human.click(int(x), int(y))

    def type(self, text: str, prose: bool) -> None:
        if all(" " <= char <= "~" for char in text):
            self.human.type_text(text, prose=prose)
        else:
            self.paste_text(text)

    @property
    def panel_x(self) -> float:
        return self._screen.shape[1] * PANEL_LEFT

    def go(self, url: str) -> None:
        """Open `url` by pasting it into the address bar: faster than typing it out."""
        if not self.client.focus_address_bar():
            self.human.key_press("ctrl+l", clear_modifiers=True)
            time.sleep(0.2)
        self.human.key_press("ctrl+a", clear_modifiers=True)
        self.client.write_clipboard(url)
        self.human.key_press("ctrl+v", clear_modifiers=True)
        time.sleep(0.3)
        self.human.key_press("Return", clear_modifiers=True)

    def over_page(self) -> None:
        """The wheel scrolls what is under the pointer: after pasting an address it rests on the
        address bar, which scrolls nothing. Move it onto the page's middle first."""
        height, width = self._screen.shape[:2]
        self.human.move_to(int(width * 0.58), int(height * 0.57))
        time.sleep(0.2)

    def settled(self, found: dict, label: str) -> dict:
        """`found` once the window around it has stopped moving: the picture dialog loads its photo
        grid after the Upload button, and a click into the shift opens an old photo instead."""
        for _ in range(5):
            time.sleep(1.2)
            again = [item for item in self.items() if label.casefold() in _norm(item["text"])]
            if not again:
                return found
            moved = min(again, key=lambda item: abs(item["center"][1] - found["center"][1]))
            if abs(moved["center"][0] - found["center"][0]) < 6 and abs(moved["center"][1] - found["center"][1]) < 6:
                return moved
            found = moved
        return found

    def wait_heading(self, heading: str, timeout: float) -> list[dict]:
        deadline = time.time() + timeout
        items = self.items()
        while heading_of(items, heading, self.panel_x) is None and time.time() < deadline:
            time.sleep(1.5)
            items = self.items()
        return items

    def by_menu(self, section: str, heading: str) -> list[dict] | None:
        """The section reached the way a person does: the About tab, then its menu item.
        None when the tab or the item is not on screen."""
        entry = MENU.get(section)
        if entry is None:
            return None
        items = self.items()
        if menu_item(items, entry, self.panel_x) is None:
            tab = about_tab(items, self.panel_x)
            if tab is None:
                items = self.profile_top()
                tab = about_tab(items, self.panel_x)
                if tab is None:
                    return None
            self.click(tab)
            time.sleep(SECTION_WAIT_S)
            items = self.items()
        item = menu_item(items, entry, self.panel_x)
        if item is None and menu_item(items, "Intro", self.panel_x) is not None:
            # Later items sit below the fold: scroll and look in the menu's column.
            self.over_page()
            for _ in range(2):
                self.human.scroll("down", 3)
                time.sleep(1.2)
                item = menu_column_item(self.items(), entry, self.panel_x)
                if item is not None:
                    break
        if item is None:
            return None
        self.click(item)
        time.sleep(2.0)
        items = self.wait_heading(heading, 10)
        return items if heading_of(items, heading, self.panel_x) is not None else None

    def open_section(self, section: str, heading: str) -> list[dict]:
        """The section, once its heading has drawn: the one on screen if it is already open,
        else by the About menu, else by its address."""
        items = self.items()
        if heading_of(items, heading, self.panel_x) is None:
            items = self.by_menu(section, heading)
        if items is None:
            self.log("INFO", f"Page info: About menu did not open {section}; going by its address")
            self.go(section_url(self.profile_url, section))
            time.sleep(SECTION_WAIT_S)
            items = self.wait_heading(heading, 15)
        items = self.bring_up(heading, items)
        # The heading draws before the rows under it: read until the panel stops changing.
        for _ in range(4):
            time.sleep(1.5)
            again = self.items()
            if self.panel_texts(again) == self.panel_texts(items):
                return again
            items = again
        return items

    def bring_up(self, heading: str, items: list[dict]) -> list[dict]:
        """Scroll the section's heading into the upper part of the screen: reached from the
        menu, the panel starts near the bottom, its editor's buttons out of sight."""
        for _ in range(3):
            head = heading_of(items, heading, self.panel_x)
            if head is None or head["center"][1] < self._screen.shape[0] * 0.4:
                break
            self.over_page()
            self.human.scroll("down", 3)
            time.sleep(1.2)
            items = self.items()
        return items

    def panel_texts(self, items: list[dict]) -> list[str]:
        return sorted(_norm(item["text"]) for item in items if item["center"][0] > self.panel_x)

    # --- saving -------------------------------------------------------------------------------
    def save(self, items: list[dict], below_y: float, wait: float = SAVE_WAIT_S, button: str = "Save",
             gone: str = "Cancel") -> None:
        """The editor's Save button below `below_y`, or Cancel in a dry run; then waits for the
        editor to close. An editor still open after Save means Facebook did not take the value."""
        def lowest(label):
            found = [item for item in items if _norm(item["text"]) == _norm(label) and item["center"][1] > below_y]
            return min(found, key=lambda item: item["center"][1]) if found else None
        save, cancel = lowest(button), lowest(gone)
        if save is None:
            raise StepFailed(f"no {button} button; screen shows {[i['text'] for i in items][:25]}")
        if self.dry_run:
            self.log("INFO", "Dry run: not saving")
            if cancel is not None:
                self.click(cancel)
            else:
                self.human.key_press("Escape")
            time.sleep(1.5)
            self.discard_prompt()
            raise DryRun()
        self.click(save)
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(1.5)
            now = self.items()
            if not any(_norm(item["text"]) == _norm(button) and item["center"][1] > below_y - 5
                       and abs(item["center"][0] - save["center"][0]) < 60 for item in now):
                time.sleep(1.0)
                return
        self.capture_evidence("page_info_not_saved", error_code="not_saved")
        raise StepFailed("needs verification: Facebook kept the editor open after Save")

    def discard_prompt(self) -> None:
        """Facebook asks before dropping a photo just chosen: discard it."""
        # The button, not the prompt's title "Discard Changes", which is read first.
        buttons = [item for item in self.items() if _norm(item["text"]) in ("discard", "leave")]
        if buttons:
            self.click(max(buttons, key=lambda item: item["center"][1]))
            time.sleep(1.5)

    # --- text fields --------------------------------------------------------------------------
    def fill_text(self, field: str, value: str) -> str:
        section, heading, label = SECTIONS[field]
        items = self.open_section(section, heading)
        row = empty_row(items, heading, label, self.panel_x)
        head = heading_of(items, heading, self.panel_x)
        if head is None:
            raise StepFailed(f"no {heading} section; screen shows {[i['text'] for i in items][:25]}")
        if row is not None:
            self.click(row)
            _, items = self.wait_for(("Cancel",), EDITOR_WAIT_S)
        else:
            # Some sections open with their editor already showing (the Intro's "Edit bio"
            # box): an empty one shows its placeholder; a filled one shows the value instead.
            box = open_editor(items, head, PLACEHOLDERS[field], self.panel_x) if field in OPENS_INLINE else None
            if box is None:
                return self.replace_text(field, value, items, head) if self.overwrite else "already_set"
        placeholder = [item for item in items if _norm(item["text"]) == _norm(PLACEHOLDERS[field])
                       and item["center"][1] > head["center"][1] + ROW_BELOW[0]]
        if placeholder:
            self.click(min(placeholder, key=lambda item: item["center"][1]))
            time.sleep(0.4)
        text = national_number(value) if field == "phone" else value
        self.type(text, prose=field == "bio")
        time.sleep(0.8)
        self.save(self.items(), head["center"][1])
        # The editor has closed onto the same section: the value should be in its row now.
        items = self.open_section(section, heading)
        head = heading_of(items, heading, self.panel_x)
        if empty_row(items, heading, label, self.panel_x) is not None or (
                field in OPENS_INLINE and head is not None
                and open_editor(items, head, PLACEHOLDERS[field], self.panel_x) is not None):
            self.log("WARN", f"Page info {field}: still empty after saving")
            return "failed: still empty after saving"
        return "filled"

    def replace_text(self, field: str, value: str, items: list[dict], head: dict) -> str:
        """Overwrite: the row's value replaced by `value`, unless it already reads the same."""
        section, heading, _ = SECTIONS[field]
        current = row_value(items, head, self.panel_x, field)
        if current is None:
            raise StepFailed(f"could not read the {heading} row; screen shows {[i['text'] for i in items][:25]}")
        if same_value(field, current["text"], value):
            return "already_set"
        self.log("INFO", f"Page info {field}: the Page shows {current['text'][:60]!r}; replacing it")
        if field in OPENS_INLINE and any(_norm(i["text"]) == "edit bio" for i in items):
            box = current  # the Intro's bio box is open already: its text is the field
        else:
            self.capture_evidence(f"page_info_{field}_before_edit", self._screen)
            # The row's pencil, at the panel's right edge on the value's line.
            self.click((self._screen.shape[1] * PENCIL_X, current["center"][1]))
            _, items = self.wait_for(("Cancel",), EDITOR_WAIT_S)
            box = editor_value(items, head, current["text"], field)
            if box is None:
                raise StepFailed(f"the {heading} editor did not show the old value {current['text'][:40]!r}; "
                                 f"panel shows {[i['text'][:40] for i in items if i['center'][0] > self.panel_x][:20]}")
        self.click(box)
        time.sleep(0.3)
        self.human.key_press("ctrl+a", clear_modifiers=True)
        time.sleep(0.2)
        text = national_number(value) if field == "phone" else value
        self.type(text, prose=field == "bio")
        time.sleep(0.8)
        self.save(self.items(), head["center"][1])
        items = self.open_section(section, heading)
        head = heading_of(items, heading, self.panel_x)
        now = row_value(items, head, self.panel_x, field) if head else None
        if now is None or not same_value(field, now["text"], value):
            self.log("WARN", f"Page info {field}: the new value did not show after saving")
            return "failed: the new value did not show after saving"
        return "replaced"

    def fill_bio(self, value: str) -> str:
        return self.fill_text("bio", value)

    def fill_email(self, value: str) -> str:
        return self.fill_text("email", value)

    def fill_phone(self, value: str) -> str:
        return self.fill_text("phone", value)

    def fill_website(self, value: str) -> str:
        items = self.open_section("directory_links", "Links")
        head = heading_of(items, "Links", self.panel_x)
        if head is None:
            raise StepFailed(f"no Links section; screen shows {[i['text'] for i in items][:25]}")
        if has_link(items, head):
            return "already_set"
        raise StepFailed("adding a website is not supported on PC yet")

    def fill_address(self, value: dict) -> str:
        items = self.open_section("directory_basic_info", "Address")
        if heading_of(items, "Address", self.panel_x) is None:
            raise StepFailed(f"no Address section; screen shows {[i['text'] for i in items][:25]}")
        if empty_row(items, "Address", "Address", self.panel_x) is None:
            return "already_set"
        raise StepFailed("adding an address is not supported on PC yet")

    # --- photos -------------------------------------------------------------------------------
    def profile_top(self, reload: bool = True) -> list[dict]:
        """The Page's profile scrolled to its very top (cover, picture and name in view). Chrome
        can restore the old scroll position after the page draws, so scroll only once the name
        is up, and keep scrolling until the screen stops moving."""
        if reload:
            self.go(PROFILE_URL)
            time.sleep(SECTION_WAIT_S)
        name = _norm((self.profile_config or {}).get("name") or "")
        deadline = time.time() + 15
        items = self.items()
        # The left panel shows the name at once; wait for the profile's own.
        while time.time() < deadline and not any(_norm(item["text"]) == name and item["center"][0] > 600
                                                 for item in items):
            time.sleep(1.0)
            items = self.items()
        self.over_page()
        for _ in range(4):
            self.human.scroll("up", 10)
            time.sleep(1.2)
            again = self.items()
            if sorted(_norm(i["text"]) for i in again) == sorted(_norm(i["text"]) for i in items):
                return again
            items = again
        return items

    def page_name(self, items: list[dict]) -> dict:
        name = _norm((self.profile_config or {}).get("name") or "")
        found = [item for item in items if _norm(item["text"]) == name and item["center"][0] > 600]
        if not found:
            raise StepFailed(f"the Page's name {name!r} is not on its profile")
        return max(found, key=lambda item: item["bounds"][3] - item["bounds"][1])

    def profile_state(self, items: list[dict] | None = None) -> tuple[bool, tuple[float, float]]:
        """Whether the profile picture is still Facebook's default, from `items` (the screen just
        read) or a fresh profile view."""
        items = self.profile_top() if items is None else items
        circle = find_profile_circle(self._screen, self.page_name(items))
        if circle is None:
            raise StepFailed("could not find the profile picture")
        centre, radius = circle
        return default_profile_picture(self._screen, centre, radius * 0.9), centre

    def attach(self, path: str) -> None:
        if not self.attach_file_gtk(path):
            raise StepFailed("the file chooser did not take the photo")

    def fill_profile_photo(self, path: str) -> str:
        default, centre = self.profile_state()
        if not default and not self.overwrite:
            return "already_set"
        if default:
            time.sleep(3.0)  # a picture still loading looks flat: judge the same view again
            default, centre = self.profile_state(self.items())
            if not default and not self.overwrite:
                return "already_set"
        self.click(centre)
        choose, _ = self.wait_for(("Choose profile picture",), EDITOR_WAIT_S)
        self.click(choose)
        upload, _ = self.wait_for(("Upload photo",), EDITOR_WAIT_S, exact=False)
        upload = self.settled(upload, "Upload photo")
        self.click(upload)
        self.attach(path)
        _, items = self.wait_for(("Save",), 30)
        self.capture_evidence("page_info_profile_preview", self._screen)
        self.save(items, 0, PHOTO_SAVE_WAIT_S)
        return "filled" if default else "replaced"

    def fill_cover_photo(self, path: str) -> str:
        on_profile = "sk=" not in (self.client.get_current_url() or "sk=")
        items = self.profile_top(reload=not on_profile)
        add = cover_button(items, self.page_name(items))
        replacing = False
        if add is None:
            if not self.overwrite:
                return "already_set"
            add = cover_button(items, self.page_name(items), "Edit cover photo")
            if add is None:
                raise StepFailed("no Add or Edit cover photo button on the cover")
            replacing = True
        self.click(add)
        upload, _ = self.wait_for(("Upload photo",), EDITOR_WAIT_S)
        self.click(upload)
        self.attach(path)
        # Facebook shows the new cover one of two ways: a "Update Cover Photo" window with
        # Save, or in place on the cover with a "Cancel / Save changes" bar at the top.
        title, items = self.wait_for(("Update Cover Photo", "Save changes"), 30)
        if _norm(title["text"]) == "save changes":
            time.sleep(1.5)  # the photo draws onto the cover after the bar
            items = self.items()
            self.capture_evidence("page_info_cover_preview", self._screen)
            self.save(items, 0, PHOTO_SAVE_WAIT_S, button="Save changes")
            return "replaced" if replacing else "filled"
        # The chooser window has the same title, so wait for the preview's Save button: a slow
        # upload keeps the chooser up with a spinner for a while.
        deadline = time.time() + PHOTO_SAVE_WAIT_S
        while not any(_norm(item["text"]) == "save" and item["center"][1] > title["center"][1] for item in items):
            if time.time() > deadline:
                break  # save() reports what the screen shows
            time.sleep(2.0)
            items = self.items()
            title = heading_of(items, "Update Cover Photo") or title
        time.sleep(1.5)  # the photo draws into the dialog after its buttons
        items = self.items()
        self.capture_evidence("page_info_cover_preview", self._screen)
        self.save(items, title["center"][1], PHOTO_SAVE_WAIT_S)
        return "replaced" if replacing else "filled"

    def photos_still_empty(self, fields: list[str]) -> dict[str, bool]:
        """The photos just saved, judged again from one view of the profile's top."""
        items = self.profile_top()
        out = {}
        if "profile_photo" in fields:
            out["profile_photo"] = self.profile_state(items)[0]
        if "cover_photo" in fields:
            out["cover_photo"] = cover_button(items, self.page_name(items)) is not None
        return out

    # --- the run ------------------------------------------------------------------------------
    def run(self) -> bool:
        self.set_stage("opening")
        self.go(PROFILE_URL)
        time.sleep(SECTION_WAIT_S + 2)
        self.profile_url = self.client.get_current_url() or ""
        try:
            self.wait_for(("Manage Page",), 20)
        except StepFailed:
            self.capture_evidence("page_info_not_a_page", error_code="not_a_page")
            self.result_error = "This account does not act as a Page here (no Manage Page panel)."
            return False
        self.set_stage("filling")
        fields: dict[str, str] = {}
        for field in ORDER:
            if field not in self.values:
                continue
            self.log("STEP", f"Page info: {field}")
            try:
                outcome = getattr(self, f"fill_{field}")(self.values[field])
            except DryRun:
                outcome = "would_fill"
            except StepFailed as failure:
                outcome = f"failed: {str(failure)[:200]}"
                self.capture_evidence(f"page_info_{field}", error_code=f"{field}_failed")
                self.human.key_press("Escape", check=False)
                time.sleep(1.0)
                self.discard_prompt()  # "Discard Changes?" would cover the next field's screen
            except Exception as failure:  # one field's surprise should not lose the others
                outcome = f"failed: {type(failure).__name__}: {str(failure)[:180]}"
                self.capture_evidence(f"page_info_{field}", error_code=f"{field}_error")
            fields[field] = outcome
            self.log("INFO", f"Page info {field}: {outcome[:160]}")
        self.set_stage("verifying_fields")
        # Text fields are checked in place right after Save; the photos once more here, since
        # Facebook takes a moment to show a new picture.
        saved = [field for field in ("profile_photo", "cover_photo") if fields.get(field) == "filled"]
        if saved:
            try:
                for field, empty in self.photos_still_empty(saved).items():
                    if empty:
                        fields[field] = "failed: still empty after saving"
                        self.log("WARN", f"Page info {field}: still empty after saving")
            except StepFailed as failure:
                self.log("WARN", f"Page info photos: could not check them again ({failure})")
        self.capture_evidence("page_info_done")
        self.result_extra = {"page_info": True, "fields": fields}
        return True
