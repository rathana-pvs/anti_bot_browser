"""Switch a phone account from the person's profile into one of its Pages.

From the feed: the ☰ menu shows what the account acts as. A person's menu has "Create Facebook Page" under
the name and a Friends row; a Page's has neither. On a Page nothing is tapped and the run is done (the
profile is never the test: a person in professional mode shows followers and no friends, like a Page).
As the person it switches from that same open menu: the ∨ beside the person's name (or See all profiles),
and the first row the profile switcher tags as a Page. The menu, read again, confirms it. The Page's name
comes from that menu; its profile is opened only when the menu did not name it.

Switching is safe to run again: a second run finds the account on its Page and stops there.

The result's ``page`` says how it ended: ``already_page``, ``switched``, ``no_page`` (the switcher listed
no Page), or ``failed``. ``account_snapshot`` carries the Page's header, so Page Manager links the Page
like after a warming visit.
"""

from __future__ import annotations

import re
import time
from typing import Callable

from backend.services.adb_client import AdbError

from phone.device import KEY_BACK, KEY_HOME, PhoneError
from phone.flows import AccountBlocked, Flows, StepFailed, blocked_fields
from phone.page_create import (CREATE_IN_MENU, MENU_NAME_LEFT_PX, MENU_NAME_ROW_PX, SEE_ALL_PROFILES, SWITCH_OFFER,
                               SWITCHED, SWITCHER_ARROW_X, PageCreator, menu_closed, menu_name_line, same_name)
from phone.screen import (PAGE_INTRO, Line, feed_bar, match, page_header, page_intro, personal_header, same_screen, squash,
                          texts)

# Rows of the profile switcher that are never a Page to switch into.
NOT_A_PROFILE = [
    "Create new profile or Page", "Create new profile", "Create a Page", "Create Page", "Create Facebook Page",
    "Create", "Add account", "Add another account", "Log into another account", "Log in to another account",
    "Log out", "Switch profile", "Switch profiles", "Switch to", "Your profiles", "Profiles", "Pages", "Page",
    "See all profiles", "See all Pages", "See all", "See more", "Settings and privacy", "Settings & privacy",
    "Help and support", "Your shortcuts", "Manage profiles", "Professional dashboard", "Cancel", "Close", "Done",
    "Menu", "facebook",
    # The ☰ menu's own rows: it can still show behind (or instead of) the switcher.
    "Creator Dashboard", "Business Dashboard", "Meta AI", "Saved", "Memories", "Groups", "Feeds", "Marketplace",
    "Video", "Events", "Reels", "Friends", "Messenger", "Subscriptions", "Facebook Plus", "Meta One", "Upgrades",
    "Also from Meta", "Edits", "Threads", "Instagram", "WhatsApp", "Meta Business Suite", "Meta Verified",
    # The switcher sheet's foot (December 2026).
    "Go to Meta Account settings", "Meta Account settings", "Meta",
]
NOT_A_PROFILE_KEYS = {squash(text) for text in NOT_A_PROFILE}
MENU_LEFTOVER_PX = 30   # 1080-wide px: a line reading the same this close to where the menu had it is the menu's
# 1080-wide px: a line centred left of this is in the rows' picture column — a Page logo's own text
# ("BREAKING", "NEWS"), never a name, which starts right of the picture.
AVATAR_COLUMN_PX = 200
# A row's second line: "3 notifications", "Page · News", "2 new messages", "Admin".
SUBTITLE = re.compile(r"(\d+\+?\s+(new\s+)?(notifications?|messages?|updates?))|^\s*page\s*[·•.\-]|^\s*admin\s*$",
                      re.IGNORECASE)
FRIENDS_ROW = re.compile(r"friends\s*\(", re.IGNORECASE)   # "Friends (0 online)"
# Rows any menu has below its top card, so the menu is known to be on screen.
MENU_ROWS = ["Your shortcuts", "Saved", "Memories", "Help and support", "Settings and privacy", "Settings & privacy"]
# The switcher sheet's buttons under its profile list (December 2026: the person's row, their Pages, then these).
SHEET_END = ["Create Facebook Page", "Create new profile or Page", "Create new profile", "Go to Meta Account settings",
             "Add account", "Add another account", "Log into another account", "See all profiles"]
SHEET_TITLES = ["Switch profile", "Switch profiles", "Your profiles", "Select profile", "Choose profile"]
# A row's Page tag under its name: the "Page" chip or a "Page · News" subtitle (December 2026).
PAGE_TAG = re.compile(r"^\s*page\s*([·•.\-].*)?$", re.IGNORECASE)
PAGE_TAG_BELOW_PX = 160   # 1080-wide px: how far under a row's name its tag can sit
PAGE_TAG_ACROSS_PX = 300  # and how far across from the name's centre
# Menu rows only a person has: Marketplace, though a Page's menu can list it too (The Global Current,
# December 2026), so it decides only when no Page-only row is on screen.
PERSON_ONLY_KEYS = {squash("Marketplace")}
# Menu rows only a Page has: a person's menu says "Creator Dashboard" (December 2026: every Page menu with a
# Business Dashboard was a Page; some Pages show Creator Dashboard instead).
PAGE_ONLY_KEYS = {squash("Business Dashboard")}
PROFILE_READS = 2
SHEET_READS = 8   # reads of the profile switcher while it loads (about 20 s)
SWITCH_WAIT_S = 40
# The ∨ that opens the profile switcher, as OCR reads it on the name's row. The layout with the tab bar above a
# "Menu" title (December 2026) has it near the right edge, and SWITCHER_ARROW_X is then the Page's round
# quick-switch icon instead, which switches straight into the Page.
ARROW_TEXTS = {"v", "∨", "⌄", "˅", "﹀"}
ARROW_ROW_PX = 60   # 1080-wide px: how far above or below the name's centre the ∨ can sit
# 1080-wide px: the ∨ in the layout with a "Menu" title above the top card, where OCR can miss it (Supusepa
# Matung, December 2026: ∨ at 956-967 on every phone seen; a tap at SWITCHER_ARROW_X hit the Page icon's badge).
MENU_TITLE_ARROW_X = 960
INTRO_SKIPS = 3


def arrow_on_row(lines: list[Line], y: float, left: float, tolerance: float) -> Line | None:
    """The rightmost ∨ OCR read on the row at height `y`, right of `left`; None when it read none."""
    arrows = [line for line in lines if line.text.strip().lower() in ARROW_TEXTS
              and abs(line.point[1] - y) <= tolerance and line.point[0] > left]
    return max(arrows, key=lambda line: line.point[0]) if arrows else None


def menu_leftover(line: Line, menu: list[Line], tolerance: float = MENU_LEFTOVER_PX) -> bool:
    """The line reads the same as one of the menu's (read before the switcher opened), where the menu had it."""
    return any(squash(old.text) == squash(line.text) and abs(old.point[1] - line.point[1]) <= tolerance
               for old in menu)


def switcher_top(lines: list[Line], current: str, menu: list[Line], tolerance: float = MENU_LEFTOVER_PX) -> float | None:
    """Where a switcher sheet without a title starts: at the person's own row, which it always lists first
    (December 2026: Antionette Millie's sheet had only a grab handle). The menu's top card behind it names
    the person too, so a line where the menu had it does not count. None when the sheet does not name them."""
    own = [line.point[1] for line in lines
           if current and same_name(line.text, current) and not menu_leftover(line, menu, tolerance)]
    return min(own) if own else None


def switcher_rows(lines: list[Line], current: str, top: float, bottom: float,
                  menu: list[Line] = (), avatar_right: float = AVATAR_COLUMN_PX) -> list[Line]:
    """The profiles the switcher lists between `top` and `bottom`, top first, without the one in use
    (`current`), the switcher's own buttons, the rows' subtitles, the menu's own rows, any line still
    where the menu (`menu`, read before the switcher opened) had it, and text in the picture column (left
    of `avatar_right`). Each needs two letters or more."""
    rows = []
    for line in lines:
        if menu_leftover(line, menu):
            continue
        text = line.text.strip()
        if not top < line.point[1] < bottom or line.point[0] < avatar_right:
            continue
        if len(re.findall(r"[^\W\d_]", text)) < 2 or len(text) > 80:
            continue
        if squash(text) in NOT_A_PROFILE_KEYS or SUBTITLE.search(text) or FRIENDS_ROW.match(text):
            continue
        if current and same_name(text, current):
            continue
        rows.append(line)
    return sorted(rows, key=lambda line: (line.point[1], line.point[0]))


def sheet_bottom(lines: list[Line], top: float, bottom: float) -> float:
    """Where the switcher's profile list ends: at its first button under `top` ("Create Facebook Page",
    "Go to Meta Account settings"…), else `bottom`. December 2026: the person's row, their Pages, then those."""
    ends = [line.point[1] for line in lines if top < line.point[1] < bottom
            and any(squash(line.text) == squash(text) for text in SHEET_END)]
    return min(ends, default=bottom)


def page_rows(rows: list[Line], lines: list[Line], below: float = PAGE_TAG_BELOW_PX,
              across: float = PAGE_TAG_ACROSS_PX) -> list[Line]:
    """The rows the switcher tags as a Page: a "Page" chip or "Page · …" subtitle just under the name. Only
    those are tapped, so a word OCR finds elsewhere on the sheet (a logo's "NEWS") never is."""
    tags = [line for line in lines if PAGE_TAG.match(line.text)]
    return [row for row in rows
            if any(0 < tag.point[1] - row.point[1] <= below and abs(tag.point[0] - row.point[0]) <= across
                   for tag in tags)]


def card_pages(rows: list[Line], lines: list[Line], bottom: float) -> list[Line]:
    """The rows of the person's own card when the switcher tags none as a Page: the card lists the person,
    their Pages, then "Create Facebook Page", which must close the list at `bottom` (December 2026: Yvonne
    Stacy's sheet listed The Express Desk with no "Page" chip, and the run skipped her as having no Page)."""
    closes = any(squash(line.text) == squash("Create Facebook Page") and abs(line.point[1] - bottom) < 1
                 for line in lines)
    return list(rows) if closes else []


def menu_acting_as(lines: list[Line]) -> str | None:
    """What the account acts as, from the ☰ menu at its top. December 2026: a person's menu has "Create
    Facebook Page" under the name and a "Friends (N online)" row; a Page's has neither, and goes from its
    top card straight to "Your shortcuts" or the shortcut rows. The profile can't tell: a person in
    professional mode shows followers and no friends, like a Page. None when the menu is not on screen."""
    if match(lines, CREATE_IN_MENU) or any(FRIENDS_ROW.match(line.text.strip()) for line in lines):
        return "profile"
    if any(squash(line.text) in PAGE_ONLY_KEYS for line in lines):
        return "page"
    if any(squash(line.text) in PERSON_ONLY_KEYS for line in lines):
        # Limandau Tanamal, December 2026: a person with a Page whose menu had neither row above, taken for
        # the Page twice. A Page can't use Marketplace; his menu lists it.
        return "profile"
    if any(match(lines, text) for text in MENU_ROWS):
        return "page"
    return None


class PageSwitcher(PageCreator):
    """The menu helpers of Create Page, without a Page to make."""

    person_name = ""                            # the person's name, from the check's menu
    open_menu_lines: list[Line] | None = None   # the check's menu, left open for the switcher
    intro_page: str | None = None               # the Page a tap switched straight into ("" unnamed), if any

    def __init__(self, flows: Flows):  # noqa: D107 - the parent's checks are for a Page name and category
        self.flows, self.dev, self.log = flows, flows.device, flows.log
        self.name = self.category = ""
        self.dry_run = False
        self.create_tapped = False
        self.menu_name = ""
        self.person_name = ""
        self.open_menu_lines = None
        self.intro_page = None

    def switcher_arrow(self, lines: list[Line]) -> tuple[float, float] | None:
        """The ∨ beside the person's name. Create Page looks for it only in a menu with a Friends row; here
        any menu `menu_acting_as` calls the person's will do (Limandau Tanamal, December 2026: no Friends row,
        Marketplace instead, and the run stopped with the ∨ on screen)."""
        dev = self.dev
        arrow = super().switcher_arrow(lines)
        if arrow is None and menu_acting_as(lines) == "profile":
            name = menu_name_line(lines, dev.pt(0, MENU_NAME_ROW_PX[0])[1], dev.pt(0, MENU_NAME_ROW_PX[1])[1],
                                  dev.pt(MENU_NAME_LEFT_PX, 0)[0], dev.pt(SWITCHER_ARROW_X - 60, 0)[0])
            arrow = None if name is None else (dev.pt(SWITCHER_ARROW_X, 0)[0], name.point[1])
        if arrow is None:
            return None
        # Aim at the ∨ itself when OCR read it on that row: at SWITCHER_ARROW_X some layouts show the Page's
        # quick-switch icon, not the ∨.
        seen = arrow_on_row(lines, arrow[1], dev.pt(MENU_NAME_LEFT_PX, 0)[0], dev.pt(0, ARROW_ROW_PX)[1])
        if seen is not None:
            return seen.point
        if any(line.text.strip() == "Menu" and line.point[1] < arrow[1] for line in lines):
            return dev.pt(MENU_TITLE_ARROW_X, 0)[0], arrow[1]
        return arrow

    async def skip_intro(self, lines: list[Line]) -> None:
        """Past Facebook's Feed intro for the Page just switched into: Skip, else Back, until it is gone."""
        dev = self.dev
        for _ in range(INTRO_SKIPS):
            if page_intro(lines) is None:
                return
            skip = match(lines, "Skip", exact=True)
            self.log(event="page_switch", step="page intro", tap="Skip" if skip else "Back")
            if skip:
                await dev.tap(skip)
            else:
                await dev.key(KEY_BACK)
            await dev.settle(quiet=1.0, timeout=3.0)
            lines = await dev.read()

    async def close_menu(self) -> None:
        """Back to the feed from the open ☰ menu: one Back, then a read that the feed shows. The full way back
        to the feed (which first waits for feed words the menu hides) only when that read does not show it."""
        dev = self.dev
        self.open_menu_lines = None
        await dev.key(KEY_BACK)
        await dev.settle(quiet=0.5, timeout=2.0)
        if menu_closed(await dev.read()):
            return
        await self.flows.discard_until_feed()

    async def acting_as(self, step: str = "check", keep_open: bool = False) -> tuple[str | None, dict | None]:
        """("page", header) when the account acts as a Page, ("profile", None) when it acts as the person,
        (None, None) when the menu could not tell. Decided from the ☰ menu (see `menu_acting_as`). With
        `keep_open`, a person's menu is left open for the switcher (`open_menu_lines`)."""
        dev = self.dev
        lines: list[Line] = []
        kind = None
        for attempt in range(1, PROFILE_READS + 1):
            if attempt > 1:
                await self.close_menu()
                await dev.settle(timeout=3.0)
            self.menu_name = ""   # only this read's name: never the person's name kept from before a switch
            lines = await self.open_menu()
            self.note_menu_name(lines)
            kind = menu_acting_as(lines)
            if kind == "page":
                # "page" rests on rows a person's menu lacks, so a menu still loading (QWD Gazette, December
                # 2026: grey tiles, bare rows) could pass for one. Look again once it settled.
                await dev.settle(quiet=1.0, timeout=3.0)
                again = await dev.read()
                if menu_acting_as(again) == "profile":
                    lines, kind = again, "profile"
                    self.note_menu_name(lines)
            dev.snapshot(f"page_switch_{step}_menu_{attempt}")
            self.log(event="page_switch", step=f"{step} menu", acting_as=kind, name=self.menu_name or None,
                     attempt=attempt, screen=texts(lines, 10))
            if kind:
                break
        if kind == "profile":
            self.person_name = self.menu_name
            if keep_open:
                self.open_menu_lines = lines
                return kind, None
        await self.close_menu()
        if kind != "page":
            return kind, None
        return "page", await self.page_snapshot()

    async def page_snapshot(self) -> dict:
        """The Page's name from the menu just read; its profile is opened only when the menu did not name it
        (or named the person, as a menu read mid-switch can)."""
        name = self.menu_name
        if name and not (self.person_name and same_name(name, self.person_name)):
            return {"kind": "page", "name": name}
        return await self.page_profile_header()

    async def page_profile_header(self) -> dict:
        """The Page's name and followers from its profile; the menu's name when the header can't be read."""
        flows, dev = self.flows, self.dev
        header = None
        try:
            await flows.open_profile(select_posts=False)
            await dev.settle(timeout=3.0)
            await flows.profile_to_top()
            await dev.settle(timeout=2.0)
            lines = await dev.read()
            dev.snapshot("page_switch_page_profile")
            if not personal_header(lines):
                header = page_header(lines, dev.width)
            await flows.discard_until_feed()
        except StepFailed as missed:
            self.log(event="page_switch", step="page profile", reason=str(missed)[:200])
        header = dict(header or {"kind": "page"})
        if not header.get("name") and self.menu_name:
            # The profile can stop scrolled just past the name, its count line at the top: the menu named it.
            header["name"] = self.menu_name
        return header

    async def open_switcher(self) -> tuple[list[Line], float, list[Line]] | None:
        """☰, then the profile switcher. Returns its lines, the height its rows start below, and the menu as
        it was before; None when the tap opened nothing (the screen did not change)."""
        dev = self.dev
        lines = menu = self.open_menu_lines or await self.open_menu()   # the check's menu, still open
        self.open_menu_lines = None
        self.note_menu_name(lines)
        more = next((text for text in SEE_ALL_PROFILES if match(lines, text)), None)
        arrow = self.switcher_arrow(lines)
        if more is not None:
            self.log(event="page_switch", step="switcher", tap=more)
            await dev.tap(match(lines, more))
        elif arrow is not None:
            # The switcher sits behind the ∨ beside the person's name.
            self.log(event="page_switch", step="switcher", tap="profile switcher arrow")
            await dev.tap(arrow)
        else:
            dev.snapshot(f"fail_page_switch_menu_{int(time.time())}")
            raise StepFailed(f"switcher: no profile switcher in the menu; {texts(lines, 10)}")
        # The sheet opens with a spinner and fills in a few seconds later (December 2026: 4 of 16 runs read it
        # still loading and gave up, two of them with a Page). Read until it lists the person and its buttons.
        lines, top, changed = [], None, False
        for attempt in range(1, SHEET_READS + 1):
            await dev.settle(quiet=1.0, timeout=4.0 if attempt == 1 else 2.0)
            lines = await dev.read()
            intro = page_intro(lines)
            if intro is not None:
                # The tap switched straight into the Page (its quick-switch icon), not opened the switcher.
                self.log(event="page_switch", step="switcher", note="the tap switched into the Page: its Feed intro shows",
                         page=intro or None)
                dev.snapshot("page_switch_page_intro")
                self.intro_page = intro
                await self.skip_intro(lines)
                return None
            if same_screen(menu, lines, tolerance=dev.pt(0, MENU_LEFTOVER_PX)[1]):
                continue
            changed = True
            top = self.sheet_top(lines, menu)
            if top is not None and sheet_bottom(lines, top, dev.height) < dev.height:
                break
            self.log(event="page_switch", step="switcher", note="the profile switcher is still loading",
                     attempt=attempt)
        dev.snapshot("page_switch_profiles")
        if not changed:
            self.log(event="page_switch", step="switcher", note="the menu did not change: no profile switcher")
            return None
        if top is None:
            # Without the sheet's own row its list can't be told from the dimmed menu behind it (Caryn
            # Theresa, December 2026: OCR read "Settinas and privacy" there and it was tapped): tap nothing.
            dev.snapshot(f"fail_page_switch_sheet_{int(time.time())}")
            raise StepFailed(f"switcher: no row for {self.menu_name or 'the person'} in the profile switcher, so "
                             f"its Pages can't be told from the menu behind it; {texts(lines, 12)}")
        return lines, top, menu

    def sheet_top(self, lines: list[Line], menu: list[Line]) -> float | None:
        """The height the switcher's rows start below: under its title, else just above the person's own row.
        None when the sheet shows neither (still loading, or OCR missed the row)."""
        dev = self.dev
        title = next((match(lines, text) for text in SHEET_TITLES if match(lines, text)), None)
        if title:
            return title[1] + dev.pt(0, 40)[1]
        own = switcher_top(lines, self.menu_name, menu, dev.pt(0, MENU_LEFTOVER_PX)[1])
        return None if own is None else own - dev.pt(0, 20)[1]

    async def switch_to_first_page(self) -> str | None:
        """Taps the first row the switcher tags as a Page. Returns its name, or None when it tags none."""
        flows, dev = self.flows, self.dev
        self.intro_page = None
        opened = await self.open_switcher()
        if self.intro_page is not None:
            return self.intro_page or "the Page"
        if opened is None:
            dev.snapshot(f"page_switch_no_page_{int(time.time())}")
            return None
        lines, top, menu = opened
        bottom = sheet_bottom(lines, top, dev.height - dev.pt(0, 80)[1])
        listed = switcher_rows(lines, self.menu_name, top, bottom, menu, dev.pt(AVATAR_COLUMN_PX, 0)[0])
        rows = page_rows(listed, lines, dev.pt(0, PAGE_TAG_BELOW_PX)[1], dev.pt(PAGE_TAG_ACROSS_PX, 0)[0])
        untagged = not rows
        if untagged:
            rows = card_pages(listed, lines, bottom)
        self.log(event="page_switch", step="profiles", current=self.menu_name or None,
                 listed=[row.text for row in listed][:8], pages=[row.text for row in rows][:8],
                 untagged=untagged and bool(rows))
        if not rows:
            dev.snapshot(f"page_switch_no_page_{int(time.time())}")
            return None
        row = rows[0]
        self.log(event="page_switch", step="switch", tap=row.text)
        await dev.tap(row.point)
        await dev.settle(timeout=3.0)
        offer_lines = await dev.read()
        offer = next((text for text in SWITCH_OFFER if match(offer_lines, text, exact=True)), None)
        if offer:  # "Switch to <Page>?" with a Switch button
            self.log(event="page_switch", step="confirm", tap=offer)
            await dev.tap(match(offer_lines, offer, exact=True))
        try:
            await flows.wait_for("switching", SWITCHED + ["What's on your mind?", "facebook", PAGE_INTRO],
                                 timeout=SWITCH_WAIT_S, evidence=False)
        except StepFailed:
            pass
        await dev.settle(quiet=1.0, timeout=5.0)
        await self.skip_intro(await dev.read())
        return row.text.strip()

    async def leave(self) -> None:
        dev = self.dev
        for _ in range(6):
            lines = await dev.read()
            if feed_bar(lines) and match(lines, "What's on your mind?"):
                return
            await dev.key(KEY_BACK)
            await dev.settle(timeout=2.0)


async def run_page_switch(device, log: Callable[..., None]) -> dict:
    """Switches the account into its first Page unless it already acts as a Page. `completed` when it ends
    on a Page (``page``: ``already_page`` or ``switched``); `skipped` when the switcher lists no Page;
    `blocked` when the account needs review; `failed` otherwise."""
    flows = Flows(device, log)
    result: dict = {"status": "failed", "stage": "open", "page": "failed", "switched": False}
    begun = device.now()
    switcher = PageSwitcher(flows)
    try:
        await flows.open_feed()
        result["stage"] = "check"
        kind, header = await switcher.acting_as("check", keep_open=True)
        if kind == "page":
            result.update(status="completed", page="already_page", page_name=header.get("name"),
                          account_snapshot=header)
        elif kind is None:
            raise StepFailed("Could not tell from the menu whether the account acts as a Page or as the person.")
        else:
            result["stage"] = "switch"
            tapped = await switcher.switch_to_first_page()
            if tapped is None:
                result.update(status="skipped", page="no_page",
                              reason="The profile switcher lists no Page for this account.")
            else:
                result.update(stage="confirm", tapped=tapped)
                person = switcher.person_name
                kind, header = await switcher.acting_as("confirm")
                named = switcher.menu_name
                if (kind != "page" and named and same_name(named, tapped)
                        and not (person and same_name(named, person))):
                    # The menu names the Page just tapped, not the person: the switch took, whatever its
                    # rows suggest.
                    kind, header = "page", {"kind": "page", "name": named}
                if kind == "page":
                    device.snapshot("page_switch_done")
                    result.update(status="completed", page="switched", switched=True,
                                  page_name=header.get("name") or tapped, account_snapshot=header)
                else:
                    device.snapshot(f"page_switch_not_switched_{int(time.time())}")
                    result["reason"] = f"Tapped {tapped!r} in the profile switcher, but the account still acts as the person."
    except AccountBlocked as blocked:
        result.update(status="blocked", reason=str(blocked), **blocked_fields(blocked))
    except (StepFailed, PhoneError, AdbError) as failure:
        result["reason"] = str(failure)[:400]
        device.snapshot(f"page_switch_failed_{int(time.time())}")
    except Exception as failure:
        result["reason"] = f"{type(failure).__name__}: {failure}"[:400]
        device.snapshot(f"page_switch_failed_{int(time.time())}")
    finally:
        result["seconds"] = round(device.now() - begun)
        log(event=result["status"], stage=result["stage"], outcome=result["page"], reason=result.get("reason"))
        try:
            await switcher.leave()
            await device.key(KEY_HOME)
        except Exception as error:
            log(event="home_failed", reason=str(error)[:200])
    return result
