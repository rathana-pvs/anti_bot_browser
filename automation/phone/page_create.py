"""Create a Facebook Page on a phone account, then switch the account into it.

From the feed: ☰, Pages, Create, (Get started), the Page name, Next, the category picked from Facebook's
suggestions, Create. Facebook then offers optional setup steps (contact info, hours, pictures, WhatsApp,
inviting friends, notifications): each is skipped. Facebook usually switches into the new Page by itself or
asks to; when it does not, the menu's profile list is used. The Page's own profile header confirms it.

Creating a Page cannot be undone by running again: a second run makes a second Page. So once Create has
been tapped the result carries ``create_tapped``, and a run that cannot then see the new Page ends
``uncertain`` (never failed, never retried): the person checks the phone.

The result's ``page`` says how it ended: ``created``, ``would_create`` (a rehearsal stopped before
Create), ``uncertain`` (Create was tapped but the Page was not seen), or ``failed``. ``switched`` says
whether the account ended up acting as the new Page.

The screen texts below follow Facebook's Android app as of December 2026, with older wordings beside them.
When Facebook renames a screen, the step fails with what the screen showed and a fail_ screenshot.
"""

from __future__ import annotations

import asyncio
import difflib
import re
import time
from typing import Callable

from backend.services.adb_client import AdbError

from phone.device import KEY_BACK, KEY_ESCAPE, KEY_HOME, PhoneError
from phone.flows import AccountBlocked, Flows, StepFailed, blocked_fields
from phone.screen import Line, Point, feed_bar, feed_title, match, menu_before_logo, page_header, same_screen, squash, texts

MENU_BUTTON_X = 69          # 1080-wide px: ☰, at the height of the "facebook" logo
LOGO_AFTER_MENU_X = 250     # 1080-wide px: the logo's centre lies right of this when a ☰ sits before it
MENU_TAB_X = 989            # 1080-wide px: the last tab (☰) of the tab bar, at the bottom or under the logo
TOP_TABS_MAX_Y = 500        # 1080-wide px: a tab bar under the logo (the classic layout) lies above this
MENU_TRIES = 3
MENU_SCROLLS = 8
# "Create Facebook Page" sits under the name at the menu's top; the others can be pushed below the screen.
# Facebook's menu can fail to load (Denna Carol, Delores Annie, December 2026: "Menu isn't available. There may be
# a technical problem. Refresh to try again."). Reopening it showed the same; its Refresh button is what loads it.
MENU_UNAVAILABLE = ["Menu isn't available", "Menu isn’t available"]
MENU_REFRESHES = 3
MENU_SCREEN = ["Settings and privacy", "Settings & privacy", "Help and support", "Your shortcuts", "Create Facebook Page"]
CREATE_IN_MENU = "Create Facebook Page"
FRIENDS_IN_MENU = re.compile(r"friends\s*\(", re.IGNORECASE)   # a person's menu: "Friends (0 online)"
# 1080-wide px: the ∨ beside the person's name that opens the profile switcher, and how far the name row
# sits above "Create Facebook Page" in the menu's top card.
SWITCHER_ARROW_X = 842
NAME_ROW_ABOVE_CREATE = 156
SEE_MORE = ["See more", "See all"]
PAGES_LABEL = re.compile(r"Pages\W{0,2}(\d{1,2}\+?)?")  # "Pages", "Pages 3", "Pages · 9+"
PAGES_SCREEN = ["Create", "+ Create", "Create new Page", "Create a Page", "Create Page", "Your Pages", "Discover"]
# The Pages screen of an account acting as a Page: these chips, and no Create.
PAGE_MODE_CHIPS = ["Invites", "Followed Pages"]
PAGE_MODE_WAIT_S = 4
MENU_POPUPS = 3             # pop-ups closed over the menu (a location prompt) before it is searched as it is
MENU_REOPENS = 1            # the menu closed while it was searched (a tap on See more can close it)
MENU_NAME_ROW_PX = (180, 340)   # 1080-wide px: where the menu's top card shows the profile in use
MENU_NAME_LEFT_PX = 150
CREATE = ["Create new Page", "Create a Page", "Create Page", "+ Create", "Create"]
GET_STARTED = ["Get started", "Get Started", "Continue"]
NAME_SCREEN = ["Page name", "Name your Page", "What's the name of your Page?", "Add a name", "Name"]
NAME_FIELD = ["Page name", "Name", "Add a name", "Enter Page name"]
# December 2026: before the name, "Which option is best for you?" offers a new Page or professional mode on
# the person's own profile ("Use your existing profile"). The new Page is always the one chosen.
PAGE_KIND_SCREEN = ["Which option is best for you"]
NEW_PAGE_OPTION = "Create a new Page"
PAGE_KIND_WAIT_S = 10
# December 2026: "Page type – Select the primary use for your Page", with Business ticked by default and Creator
# under it, then Next ("You can change this setting every 7 days"). It can show before the name or among the
# setup steps. Creator is always chosen (older wordings: Personal). Each option is a short line of its own,
# never a sentence that only mentions the word.
CREATOR_OPTION = re.compile(r"(for\s+)?(creator|personal)(\s+(use|page|account|purposes?))?", re.I)
BUSINESS_OPTION = re.compile(r"(for\s+)?(a\s+)?business(\s+(use|page|account|purposes?|or brand))?", re.I)
KIND_BUTTONS = ["Next", "Continue", "Done", "Save", "Confirm"]
# December 2026: "What category best describes <name>?" over a "Search for categories" box, with a few
# "Popular categories" chips under it and a grey Create button at the bottom.
CATEGORY_SCREEN = ["What category best describes", "Choose a category", "Search category", "Search for categories", "Category", "Categories",
                   "Search categories", "Add a category", "What's your Page about?"]
CATEGORY_FIELD = ["Search for categories", "Search categories", "Search category", "Category", "Categories", "Add a category", "Search",
                  "Choose a category"]
NEXT = ["Next", "Continue"]
CREATE_BUTTON = ["Create a Page", "Create Page", "Create"]
BUTTON_BELOW = 0.45   # of the screen height: the Create button sits low; the title bar's "Create" is not it
CHECKBOX_X = 0.906    # of the screen width: a suggestion row's tick box, when the list has one
NAME_ERRORS = ["isn't available", "not available", "can't use", "cannot use", "isn't allowed", "not allowed",
               "doesn't follow", "Choose a different name", "try a different name"]
REFUSED = ["Something went wrong", "Try again later", "You can't create", "can't create a Page",
           "temporarily blocked", "limit how often"]
# Facebook saying outright that this account may not make a Page, e.g. December 2026's toast over the form
# "Can't Create Page: You can't create new pages at this time." Nothing was made. "Something went wrong" is
# not one of these: the Page may still have been created.
DENIED = ["Can't Create Page", "You can't create", "can't create new pages", "can't create a Page",
          "temporarily blocked", "limit how often"]
# The new Page's own screens after Create, one of which shows when it was made.
MADE = ["Page created", "Your Page was created", "Finish setting up", "Set up your Page", "Customize your Page",
        "Professional dashboard", "Build your Page", "Add profile picture", "Add cover photo",
        "Add contact info", "Add hours", "Connect WhatsApp", "Invite friends", "Build Page audience",
        "Stay informed", "Grow your Page", "Welcome to your Page"]
SKIP = ["Skip", "Not now", "Not Now", "Skip for now", "Maybe later", "Later", "Done", "Next", "Close"]
SWITCH_OFFER = ["Switch now", "Switch to Page", "Switch"]
SEE_ALL_PROFILES = ["See all profiles", "See all Pages", "Switch profiles", "Your profiles"]
SWITCHED = ["Switched to", "You're now using Facebook as", "Now using Facebook as"]
NAME_MIN_RATIO = 0.82
MAX_NAME = 75
MAX_CATEGORY = 80
SETUP_STEPS = 14
SETUP_WAIT_S = 120
STEP_WAIT_S = 20
TAP_TRIES = 3
SUGGESTION_ROWS_PX = 1100   # 1080-wide px below the category field where its suggestions are listed


def same_name(a: str, b: str) -> bool:
    """One Page name read two ways: OCR drops spaces and punctuation, and a profile header can cut a long
    name or add a ✓."""
    x, y = squash(a or ""), squash(b or "")
    if not x or not y:
        return False
    if x == y or (min(len(x), len(y)) >= 6 and (x.startswith(y) or y.startswith(x))):
        return True
    return difflib.SequenceMatcher(None, x, y).ratio() >= NAME_MIN_RATIO


def menu_target(lines: list[Line], top: float, bottom: float, see_more: bool = True) -> tuple[str, Point | None]:
    """What to tap on one screen of the menu: ``("pages", point)`` for the Pages shortcut (a count badge
    OCR reads into the label, "Pages 3", still counts), else ``("see_more", point)`` for the first See
    more when `see_more`, else ``("", None)``. Only lines between `top` and `bottom` are taken."""
    shown = [line for line in lines if top < line.point[1] < bottom]
    for line in shown:
        if PAGES_LABEL.fullmatch(line.text.strip()):
            return "pages", line.point
    if see_more:
        for line in sorted(shown, key=lambda line: line.point[1]):
            if any(squash(line.text) == squash(text) for text in SEE_MORE):
                return "see_more", line.point
    return "", None


class ActingAsPage(StepFailed):
    """The account is switched into one of its Pages: Facebook offers no Create there. Nothing was made."""

    def __init__(self, page_name: str = ""):
        self.page_name = page_name
        using = f"the Page {page_name!r}" if page_name else "one of its Pages"
        super().__init__(f"This account is using {using} on the phone, so it already has a Page; "
                         "no new Page was made.")


class PageDenied(StepFailed):
    """Facebook said this account cannot create a Page (now). Create was tapped, but nothing was made."""

    def __init__(self, notice: str):
        self.notice = notice
        super().__init__(f"Facebook won't let this account create a Page right now: {notice!r}. No Page was made.")


def denial(lines: list[Line]) -> str:
    """Facebook's notice that the account may not create a Page, as read; '' when none shows. A toast can be
    split over two lines, so the lines from the one that matched to the next are joined."""
    ordered = sorted(lines, key=lambda line: line.point[1])
    for index, line in enumerate(ordered):
        if any(squash(text) in squash(line.text) for text in DENIED):
            following = ordered[index + 1].text if index + 1 < len(ordered) else ""
            joined = f"{line.text.strip()} {following.strip()}".strip()
            return joined if "pages" in squash(following) or "time" in squash(following) else line.text.strip()
    return ""


def menu_closed(lines: list[Line]) -> bool:
    """The feed shows instead of the menu: its logo and composer are only visible when the menu is shut."""
    return feed_bar(lines) is not None and match(lines, "What's on your mind?") is not None


def pages_screen_as_page(lines: list[Line]) -> bool:
    """The Pages screen as a Page sees it: Invites and Followed Pages, and no way to create one."""
    return (all(match(lines, chip, exact=True) for chip in PAGE_MODE_CHIPS)
            and not any(match(lines, text, exact=True) for text in CREATE))


def menu_name_line(lines: list[Line], top: float, bottom: float, left: float, right: float) -> Line | None:
    """The line naming the profile in use in the menu's top card, or None when no line there reads as a name.
    The leftmost: the name starts right after the picture, and the card can show a Page's round icon to its
    right whose logo OCR reads as words ("NEWS"), a little higher than the name (December 2026).

    The band reaches down to the "Your shortcuts" heading below the card when that is lower than `bottom`:
    the layout with the tab bar above a "Menu" title puts the card lower (Supusepa Matung, December 2026:
    name at 474 px of 1080, below the 340 the band used to end at, so no name and no ∨ were found)."""
    shortcuts = next((line.point[1] for line in lines if line.text.strip().lower() == "your shortcuts"
                      and line.point[1] > top), None)
    if shortcuts is not None:
        bottom = max(bottom, shortcuts)
    row = sorted((line for line in lines if top < line.point[1] < bottom and left < line.point[0] < right
                  and len(re.findall(r"[^\W\d_]", line.text)) >= 2 and not match([line], CREATE_IN_MENU)),
                 key=lambda line: (line.point[0], line.point[1]))
    return row[0] if row else None


def menu_profile_name(lines: list[Line], top: float, bottom: float, left: float, right: float) -> str:
    """The profile in use, as the menu's top card names it, or "" when no line there reads as a name."""
    line = menu_name_line(lines, top, bottom, left, right)
    return line.text.strip() if line else ""


def category_suggestion(lines: list[Line], wanted: str, field_y: float | None, top: float, gap: float,
                        rows_px: float) -> Line | None:
    """The suggestion to tap once the category is typed. The field shows the typed text as well, and it
    is above its suggestions, so the top line reading the category is the field. Where the field was
    before typing (`field_y`) is used only when no line reads it: the form can scroll up as the keyboard
    opens, which moves the field and its suggestions."""
    reading = sorted((line for line in lines if line.point[1] > top and squash(line.text) == squash(wanted)),
                     key=lambda line: line.point[1])
    if reading:
        field_y = reading[0].point[1]
    if field_y is None:
        return None
    return pick_category(lines, wanted, field_y + gap, field_y + rows_px)


def page_kind_screen(lines: list[Line]) -> bool:
    """The "Which option is best for you?" screen. Its option texts hold "name", so it must be told apart
    from the Page name screen before that one is looked for."""
    return any(match(lines, text) for text in PAGE_KIND_SCREEN)


def creator_option(lines: list[Line]) -> Line | None:
    """On the Page type choice (Business or Creator), the Creator option's line; None on any other screen."""
    creator = [line for line in lines if CREATOR_OPTION.fullmatch(line.text.strip().rstrip(".:"))]
    business = [line for line in lines if BUSINESS_OPTION.fullmatch(line.text.strip().rstrip(".:"))]
    return min(creator, key=lambda line: line.point[1]) if creator and business else None


def create_button_line(lines: list[Line], below: float, labels: list[str] = CREATE_BUTTON) -> Line | None:
    """The lowest line reading one of the button `labels` (Create's by default), under `below`."""
    found = [line for line in lines if line.point[1] > below
             and any(line.text.strip() == label for label in labels)]
    return max(found, key=lambda line: line.point[1]) if found else None


def button_enabled(image, y: float) -> bool:
    """Facebook's blue (enabled) button, judged near its left edge at height `y`, clear of its label.
    The disabled one is light grey."""
    h, w = image.shape[:2]
    row = int(min(max(y, 0), h - 1))
    patch = image[max(row - 3, 0):row + 4, int(w * 0.06):int(w * 0.10)]
    b, g, r = (float(v) for v in patch.reshape(-1, 3).mean(axis=0))
    return b > 170 and r < 90 and b - r > 100


def pick_category(lines: list[Line], wanted: str, below: float, limit: float) -> Line | None:
    """The suggestion to tap under the category field: the one that reads `wanted`, else the first whose
    text holds every word of it. Never the field itself or a line above it."""
    rows = [line for line in lines if below < line.point[1] < limit and len(line.text.strip()) >= 2]
    key = squash(wanted)
    exact = [line for line in rows if squash(line.text) == key]
    if exact:
        return min(exact, key=lambda line: line.point[1])
    words = [squash(word) for word in wanted.split() if squash(word)]
    holding = [line for line in rows if words and all(word in squash(line.text) for word in words)]
    return min(holding, key=lambda line: line.point[1]) if holding else None


class PageCreator:
    def __init__(self, flows: Flows, values: dict, dry_run: bool = False):
        self.flows, self.dev, self.log = flows, flows.device, flows.log
        self.name: str = " ".join(str(values.get("name") or "").split())[:MAX_NAME]
        self.category: str = " ".join(str(values.get("category") or "").split())[:MAX_CATEGORY]
        if not self.name or not self.category:
            raise StepFailed("the plan needs a Page name and a category")
        self.dry_run = dry_run
        self.create_tapped = False
        self.menu_name = ""

    # --- small steps --------------------------------------------------------------------------
    async def tap_until(self, step: str, tap: list[str], then: list[str], timeout: float = STEP_WAIT_S,
                        exact: bool = True) -> tuple[str, list[Line]]:
        """Taps one of `tap` until one of `then` shows: a tap made while a screen still slides in can land
        on nothing."""
        flows, dev = self.flows, self.dev
        for attempt in range(1, TAP_TRIES + 1):
            found, point, _ = await flows.wait_for(step, tap, timeout=timeout, exact=exact)
            await dev.settle(timeout=1.5)
            self.log(event="page_create", step=step, tap=found, attempt=attempt)
            await dev.tap(point)
            try:
                after, _, lines = await flows.wait_for(f"after {step}", then, timeout=10,
                                                       evidence=attempt == TAP_TRIES)
                return after, lines
            except StepFailed:
                if attempt == TAP_TRIES:
                    raise
        raise StepFailed(step)

    async def type_into(self, label_texts: list[str], value: str, kind: str, above: float = 0) -> None:
        """Taps the field whose placeholder or label reads one of `label_texts` (the lowest one below the
        title), clears it, then enters `value`. A field that opens already focused is typed into as it is."""
        dev = self.dev
        fields: list[Line] = []
        lines: list[Line] = []
        deadline = dev.now() + 15
        while not fields and dev.now() < deadline:
            lines = await dev.read()
            fields = [line for line in lines if line.point[1] > max(dev.pt(0, 300)[1], above)
                      and any(squash(line.text) == squash(label) for label in label_texts)]
            if not fields:
                await dev.settle(timeout=1.5)
        if fields:
            await dev.tap(max(fields, key=lambda line: line.point[1]).point)
            await self.flows._wait_for_keyboard()
        elif await asyncio.to_thread(dev.keyboard_shown):
            self.log(event="page_create", step=f"{kind} field", note="already focused")
        else:
            dev.snapshot(f"fail_{kind}_field_{int(time.time())}")
            raise StepFailed(f"{kind} field: none of {label_texts} on screen; {texts(lines)}")
        await self.flows._enter_text(value, kind)
        await dev.settle(timeout=1.5)

    async def hide_keyboard(self) -> None:
        if await asyncio.to_thread(self.dev.keyboard_shown):
            await self.dev.key(KEY_ESCAPE)
            await self.dev.settle(timeout=1.0)

    # --- the menu -----------------------------------------------------------------------------
    def menu_button(self, logo: Point, lines: list[Line] = ()) -> tuple[Point, str] | None:
        """The ☰ left of the "facebook" logo, or the last tab of a tab bar at the bottom or just under the logo."""
        dev = self.dev
        if logo[0] > dev.pt(LOGO_AFTER_MENU_X, 0)[0] or feed_title(lines) or menu_before_logo(lines):
            return (dev.pt(MENU_BUTTON_X, 0)[0], logo[1]), "top"
        home = dev.find_icon("home_tab")
        if home and home[1] > dev.height / 2:
            return (dev.pt(MENU_TAB_X, 0)[0], home[1]), "bottom tab"
        if home and logo[1] < home[1] < dev.pt(0, TOP_TABS_MAX_Y)[1]:
            return (dev.pt(MENU_TAB_X, 0)[0], home[1]), "top tab"
        return None

    async def open_menu(self) -> list[Line]:
        flows, dev = self.flows, self.dev
        for attempt in range(1, MENU_TRIES + 1):
            if dev.dimmed():
                await dev.key(KEY_BACK)
                await dev.settle(timeout=2.0)
            await flows.discard_until_feed()
            lines = await dev.read()
            # A sheet over the feed ("Your Meta Account is here") leaves the logo readable but hides the ☰.
            if await flows.close_interruption(lines):
                await dev.settle(timeout=2.0)
                lines = await dev.read()
            logo = feed_bar(lines)
            if logo is None:
                # A screen that opened over the feed just after it showed ("Save your login info to
                # Facebook?", still blank while it loads): the next turn's way back to the feed closes it.
                if attempt < MENU_TRIES:
                    self.log(event="page_create", step="menu", action="back to the feed", screen=texts(lines, 6))
                    await dev.settle(timeout=3.0)
                    continue
                raise StepFailed(f"menu: the facebook logo is not on screen; {texts(lines)}")
            button = self.menu_button(logo, lines)
            if button is None:
                # A screen can open over the feed between reading it and finding its tabs (Facebook's
                # location request): the next turn's way back to the feed closes it.
                if attempt < MENU_TRIES:
                    self.log(event="page_create", step="menu button", action="back to the feed", screen=texts(lines, 6))
                    await dev.settle(timeout=3.0)
                    continue
                dev.snapshot(f"fail_menu_button_{int(time.time())}")
                raise StepFailed(f"menu: no ☰ beside the logo and no tab bar; {texts(lines)}")
            point, place = button
            self.log(event="page_create", step="menu button", place=place, attempt=attempt)
            await dev.tap(point)
            try:
                loaded = await self.wait_for_menu(attempt == MENU_TRIES)
            except StepFailed:
                if attempt == MENU_TRIES:
                    raise
                continue
            if loaded:
                await dev.settle(quiet=1.0, timeout=4.0)  # the menu slides in; a tap before it stops can miss
                return await dev.read()
            dev.snapshot(f"fail_menu_unavailable_{int(time.time())}")
            raise StepFailed(f"menu: Facebook's menu did not load after {MENU_REFRESHES} refreshes "
                             f"(\"Menu isn't available\"); try again later; {texts(await dev.read(), 6)}")
        raise StepFailed("menu did not open")

    async def wait_for_menu(self, evidence: bool) -> bool:
        """Until the menu shows; its Refresh is tapped while Facebook says it isn't available. False when it
        still is not after MENU_REFRESHES taps."""
        flows, dev = self.flows, self.dev
        for refresh in range(MENU_REFRESHES + 1):
            found, _, lines = await flows.wait_for("menu", MENU_SCREEN + MENU_UNAVAILABLE, timeout=10, evidence=evidence)
            if found not in MENU_UNAVAILABLE:
                return True
            button = match(lines, "Refresh", exact=True)
            if button is None or refresh == MENU_REFRESHES:
                break
            self.log(event="page_create", step="menu", note="menu isn't available", action="refresh", attempt=refresh + 1)
            await dev.tap(button)
            await dev.settle(quiet=1.0, timeout=6.0)
        return False

    def switcher_arrow(self, lines: list[Line]) -> tuple[float, float] | None:
        """Where the ∨ that opens the profile switcher is: beside the person's name in the menu's top card.
        Found above "Create Facebook Page" when the menu shows it; a person who already has a Page sees no
        such row (December 2026: the card shows the Page's round icon and the ∨), so the name line places it.
        None when neither is on screen."""
        dev = self.dev
        create = match(lines, CREATE_IN_MENU)
        if create is not None:
            return dev.pt(SWITCHER_ARROW_X, 0)[0], create[1] - dev.pt(0, NAME_ROW_ABOVE_CREATE)[1]
        name = menu_name_line(lines, dev.pt(0, MENU_NAME_ROW_PX[0])[1], dev.pt(0, MENU_NAME_ROW_PX[1])[1],
                              dev.pt(MENU_NAME_LEFT_PX, 0)[0], dev.pt(SWITCHER_ARROW_X - 60, 0)[0])
        if name is None or not any(FRIENDS_IN_MENU.match(line.text.strip()) for line in lines):
            return None   # only a person's menu (its Friends row) has the switcher to open here
        return dev.pt(SWITCHER_ARROW_X, 0)[0], name.point[1]

    def note_menu_name(self, lines: list[Line]) -> None:
        """Keeps the name the menu's top card shows: the Page's own name when the account acts as one."""
        dev = self.dev
        name = menu_profile_name(lines, dev.pt(0, MENU_NAME_ROW_PX[0])[1], dev.pt(0, MENU_NAME_ROW_PX[1])[1],
                                 dev.pt(MENU_NAME_LEFT_PX, 0)[0], dev.pt(SWITCHER_ARROW_X - 60, 0)[0])
        if name:
            self.menu_name = name

    async def open_pages(self) -> str:
        """The menu's Pages shortcut, behind See more when the shortcuts are folded. Returns ``"pages"``
        once the Pages screen shows, or ``"create"`` when the menu's own Create Facebook Page was used
        instead (no Pages shortcut was found) and the creation screens are open.

        One pass down the menu from its top looks for both: the first See more seen (the shortcuts')
        is tapped and the pass goes on, since a pass for Pages alone would scroll past See more and a
        second pass would then start below it. A pop-up that covers the menu is closed, and a menu that
        closed (a tap on See more can shut it) is opened again. Each screen of the menu is kept as evidence."""
        dev, flows = self.dev, self.flows
        lines = await self.open_menu()
        self.note_menu_name(lines)
        opened_more = False
        reopened = popups = 0
        create_point: Point | None = None
        seen: list[str] = []
        screen_no = 0
        while screen_no <= MENU_SCROLLS:
            if popups < MENU_POPUPS and await flows.close_interruption(lines):
                popups += 1
                await dev.settle(timeout=2.0)
                lines = await dev.read()
                continue
            if menu_closed(lines):
                if reopened >= MENU_REOPENS:
                    break
                reopened += 1
                self.log(event="page_create", step="menu", note="closed while searched; opening it again",
                         screen_no=screen_no)
                lines = await self.open_menu()
                self.note_menu_name(lines)
                opened_more = False
                continue
            dev.snapshot(f"page_create_menu_{screen_no}")
            seen.extend(text for text in texts(lines, 40) if text not in seen)
            create_point = create_point or match(lines, CREATE_IN_MENU)
            kind, point = menu_target(lines, dev.pt(0, 250)[1], dev.pt(0, 2150)[1], see_more=not opened_more)
            if kind == "pages":
                self.log(event="page_create", step="pages", screen_no=screen_no)
                await dev.tap(point)
                await self.wait_for_pages()
                return "pages"
            screen_no += 1
            if kind == "see_more":
                self.log(event="page_create", step="see more", screen_no=screen_no - 1)
                opened_more = True
                await dev.tap(point)
                await dev.settle(timeout=2.0)
                lines = await dev.read()
                continue
            await flows.scroll(dev.pt(540, 1700), dev.pt(540, 900), duration=0.6)
            await dev.settle(timeout=1.5)
            after = await dev.read()
            if same_screen(lines, after):
                break
            lines = after
        if create_point is not None and await self.create_from_menu():
            return "create"
        dev.snapshot(f"fail_pages_shortcut_{int(time.time())}")
        where = "after See more" if opened_more else "and no See more"
        raise StepFailed(f"menu: no Pages shortcut {where}; the menu read {seen[:60]}")

    async def wait_for_pages(self) -> None:
        """Until the Pages screen shows. An account acting as a Page gets a Pages screen with no Create:
        it ends the run as ActingAsPage, before anything is made."""
        dev = self.dev
        await self.flows.wait_for("pages", PAGES_SCREEN + PAGE_MODE_CHIPS, timeout=STEP_WAIT_S)
        await dev.settle(timeout=2.0)
        deadline = dev.now() + PAGE_MODE_WAIT_S
        while True:
            lines = await dev.read()
            if not pages_screen_as_page(lines):
                return
            if dev.now() >= deadline:
                dev.snapshot(f"page_create_acting_as_page_{int(time.time())}")
                raise ActingAsPage(self.menu_name)
            await dev.settle(timeout=1.0)

    async def create_from_menu(self) -> bool:
        """The menu's Create Facebook Page, under the person's name in its top card: it opens the same
        creation screens as Pages → Create. True once they show (Create's name screen, its intro, or the
        Pages screen's Create button)."""
        dev = self.dev
        lines = await self.open_menu()
        point = match(lines, CREATE_IN_MENU)
        if point is None:
            self.log(event="page_create", step="create from menu", note="not in the menu", screen=texts(lines, 6))
            return False
        self.log(event="page_create", step="create from menu")
        await dev.tap(point)
        try:
            await self.flows.wait_for("create from menu", NAME_SCREEN + GET_STARTED + CREATE, timeout=STEP_WAIT_S,
                                      exact=True)
        except StepFailed:
            return False
        await dev.settle(timeout=2.0)
        return True

    # --- creating -----------------------------------------------------------------------------
    async def start_create(self) -> None:
        """From Pages to the Page name screen, through its intro and the choice of a new Page when Facebook
        shows them."""
        found, lines = await self.tap_until("create", CREATE, PAGE_KIND_SCREEN + NAME_SCREEN + GET_STARTED)
        if page_kind_screen(lines):
            await self.choose_new_page(lines)
            return
        if found in GET_STARTED and not any(match(lines, text, whole=True) for text in NAME_FIELD):
            await self.tap_until("get started", GET_STARTED, PAGE_KIND_SCREEN + NAME_SCREEN)
        await self.dev.settle(timeout=2.0)
        await self.choose_new_page()

    async def choose_new_page(self, lines: list[Line] | None = None) -> None:
        """On "Which option is best for you?": Create a new Page, then Next, until the Page name screen (or
        its intro, then the name screen) shows. Does nothing on any other screen. Professional mode for the
        person's own profile is never chosen; a screen this cannot pass fails before anything is made."""
        dev, flows = self.dev, self.flows
        lines = lines if lines is not None else await dev.read()
        if not page_kind_screen(lines):
            return
        for attempt in range(1, TAP_TRIES + 1):
            option = match(lines, NEW_PAGE_OPTION)
            if option is None:
                break
            await dev.tap(option)
            await dev.settle(timeout=1.5)
            lines = await dev.read()
            button = create_button_line(lines, dev.height * BUTTON_BELOW, NEXT)
            if button is None:
                break
            self.log(event="page_create", step="new page option", tap=button.text.strip(), attempt=attempt)
            await dev.tap(button.point)
            deadline = dev.now() + PAGE_KIND_WAIT_S
            while dev.now() < deadline:
                await dev.settle(timeout=1.5)
                lines = await dev.read()
                if page_kind_screen(lines):
                    continue
                if any(match(lines, text, exact=True) for text in GET_STARTED) \
                        and not any(match(lines, text, whole=True) for text in NAME_FIELD):
                    await self.tap_until("get started", GET_STARTED, NAME_SCREEN)
                    await dev.settle(timeout=2.0)
                    return
                if any(match(lines, text) for text in NAME_SCREEN + NAME_FIELD):
                    await dev.settle(timeout=2.0)
                    return
                await flows.close_interruption(lines)
            if not page_kind_screen(lines):
                break
        dev.snapshot(f"fail_new_page_option_{int(time.time())}")
        raise StepFailed(f"new page option: {NEW_PAGE_OPTION!r} then Next did not open the Page name; {texts(lines)}")

    async def choose_creator(self, lines: list[Line] | None = None) -> bool:
        """On the Page type choice: taps Creator, then the screen's button (Next, Continue, Done...) when it
        has one. True when the choice was on screen. Business, Facebook's default, is never kept by tapping
        on past it."""
        dev = self.dev
        lines = lines if lines is not None else await dev.read()
        option = creator_option(lines)
        if option is None:
            return False
        self.log(event="page_create", step="page type", tap=option.text.strip())
        await dev.tap(option.point)
        await dev.settle(timeout=1.5)
        dev.snapshot("page_create_creator")
        lines = await dev.read()
        button = create_button_line(lines, dev.height * BUTTON_BELOW, KIND_BUTTONS)
        if button is not None:
            self.log(event="page_create", step="page type", tap=button.text.strip())
            await dev.tap(button.point)
            await dev.settle(timeout=2.5)
        return True

    async def continue_from_menu(self) -> None:
        """After the menu's Create Facebook Page: on to the Page name screen from whichever screen it opened."""
        lines = await self.dev.read()
        if page_kind_screen(lines):
            await self.choose_new_page(lines)
            return
        if any(match(lines, text, exact=True) for text in NAME_SCREEN + NAME_FIELD):
            return
        if any(match(lines, text, exact=True) for text in GET_STARTED):
            await self.tap_until("get started", GET_STARTED, NAME_SCREEN)
            await self.dev.settle(timeout=2.0)
            return
        await self.start_create()

    async def enter_name(self) -> None:
        dev = self.dev
        if await self.choose_creator():
            await self.flows.wait_for("name after page type", NAME_SCREEN + NAME_FIELD, timeout=STEP_WAIT_S)
            await dev.settle(timeout=2.0)
        await self.type_into(NAME_FIELD, self.name, "page name")
        dev.snapshot("page_create_name")
        lines = await dev.read()
        if any(match(lines, text) for text in NAME_ERRORS):
            dev.snapshot(f"page_create_name_refused_{int(time.time())}")
            raise StepFailed(f"Facebook did not take the Page name: {texts(lines, 8)}")
        # Some versions ask for the category on the same screen as the name.
        if any(match(lines, text, whole=True) for text in CATEGORY_FIELD if text not in ("Search",)):
            return
        await self.hide_keyboard()
        _, _, lines = await self.flows.wait_for("name next", NEXT, timeout=STEP_WAIT_S, exact=True)
        self.log(event="page_create", step="name next")
        await dev.tap(match(lines, "Next", exact=True) or match(lines, "Continue", exact=True))
        found, _, lines = await self.flows.wait_for("after name", CATEGORY_SCREEN + NAME_ERRORS + ["Page type"],
                                                    timeout=STEP_WAIT_S)
        if found == "Page type":
            if await self.choose_creator(lines):
                found, _, lines = await self.flows.wait_for("after page type", CATEGORY_SCREEN + NAME_ERRORS,
                                                            timeout=STEP_WAIT_S)
            elif not any(match(lines, text) for text in CATEGORY_SCREEN + NAME_ERRORS):
                found, _, lines = await self.flows.wait_for("after name", CATEGORY_SCREEN + NAME_ERRORS,
                                                            timeout=STEP_WAIT_S)
        if found in NAME_ERRORS:
            dev.snapshot(f"page_create_name_refused_{int(time.time())}")
            raise StepFailed(f"Facebook did not take the Page name: {texts(lines, 8)}")
        await dev.settle(timeout=2.0)

    async def choose_category(self) -> None:
        """Types the category, then taps the matching suggestion Facebook lists under the field. The field
        itself then reads the category too: it is the top such line, and the suggestion is the next one."""
        flows, dev = self.flows, self.dev
        lines = await dev.read()
        field = max((line for line in lines if any(squash(line.text) == squash(label) for label in CATEGORY_FIELD)
                     and line.point[1] > dev.pt(0, 300)[1]), key=lambda line: line.point[1], default=None)
        field_y = field.point[1] if field else None
        await self.type_into(CATEGORY_FIELD, self.category, "category")
        deadline = dev.now() + STEP_WAIT_S
        chosen = None
        while chosen is None and dev.now() < deadline:
            await dev.settle(timeout=1.5)
            lines = await dev.read()
            flows.check_account(lines)
            chosen = category_suggestion(lines, self.category, field_y, dev.pt(0, 300)[1],
                                         dev.pt(0, 40)[1], dev.pt(0, SUGGESTION_ROWS_PX)[1])
        if chosen is None:
            dev.snapshot(f"fail_category_{int(time.time())}")
            raise StepFailed(f"category: no suggestion reads {self.category!r}; screen shows {texts(lines)}")
        self.log(event="page_create", step="category", tap=chosen.text, y=round(chosen.point[1]))
        await dev.tap(chosen.point)
        await dev.settle(timeout=2.0)
        await self.hide_keyboard()
        if await self.create_button(wait=3) is None:
            # Still grey: a list with tick boxes may want the box itself.
            self.log(event="page_create", step="category", note="Create still grey: tap the tick box")
            await dev.tap((dev.width * CHECKBOX_X, chosen.point[1]))
            await dev.settle(timeout=2.0)
            await self.hide_keyboard()

    async def next_or_create(self) -> tuple[str, Point | None, list[Line]]:
        """The form's bottom button: Create (any colour), Next, or a name error. Only the lower part of the
        screen counts, since the title bar can read "Create"."""
        flows, dev = self.flows, self.dev
        deadline = dev.now() + STEP_WAIT_S
        lines: list[Line] = []
        while dev.now() < deadline:
            lines = await dev.read()
            flows.check_account(lines)
            if any(match(lines, text) for text in NAME_ERRORS):
                return next(text for text in NAME_ERRORS if match(lines, text)), None, lines
            button = create_button_line(lines, dev.height * BUTTON_BELOW)
            if button is not None:
                return button.text.strip(), button.point, lines
            following = create_button_line(lines, dev.height * BUTTON_BELOW, NEXT)
            if following is not None:
                return following.text.strip(), following.point, lines
            await dev.settle(timeout=1.0)
        dev.snapshot(f"fail_create_button_{int(time.time())}")
        raise StepFailed(f"create button: neither Create nor Next on screen; {texts(lines)}")

    async def create_button(self, wait: float = 0) -> Point | None:
        """The Create button once it is blue (enabled), else None. Only a button in the lower part of the
        screen counts: the form's title bar can read "Create" too."""
        dev = self.dev
        deadline = dev.now() + wait
        while True:
            lines = await dev.read()
            image = dev.judged_image()
            button = create_button_line(lines, dev.height * BUTTON_BELOW)
            if button is not None and image is not None and button_enabled(image, button.point[1]):
                return button.point
            if dev.now() >= deadline:
                return None
            await dev.settle(timeout=1.0)

    async def press_create(self) -> None:
        dev = self.dev
        found, point, lines = await self.next_or_create()
        if found in NEXT:
            # A version with one more screen (bio, or a summary) before Create: Next until Create shows.
            for _ in range(3):
                if await self.choose_creator(lines):
                    found, point, lines = await self.next_or_create()
                    if found not in NEXT:
                        break
                    continue
                self.log(event="page_create", step="next before create", tap=found)
                await dev.tap(point)
                await dev.settle(timeout=2.5)
                found, point, lines = await self.next_or_create()
                if found not in NEXT:
                    break
            if found in NAME_ERRORS:
                raise StepFailed(f"Facebook did not take the Page name: {texts(lines, 8)}")
            if found not in CREATE_BUTTON:
                raise StepFailed(f"create button: no Create after Next; {texts(lines)}")
        enabled = await self.create_button(wait=5)
        dev.snapshot("page_create_before_create")
        if enabled is None:
            # A grey Create does nothing when tapped: say so now, while nothing has been made.
            raise StepFailed(f"create button: still grey, the category was not taken; {texts(await dev.read())}")
        if self.dry_run:
            self.log(event="page_create", action="dry run: not creating")
            return
        self.create_tapped = True
        self.log(event="page_create", step="create", tap=found)
        await dev.tap(enabled)
        await dev.settle(timeout=3.0)

    async def finish_setup(self) -> bool:
        """Skips the optional setup steps after Create until the Page's profile shows. True once the new
        Page was seen (a setup step, a "created" note, or its header)."""
        flows, dev = self.flows, self.dev
        seen = False
        deadline = dev.now() + SETUP_WAIT_S
        steps = 0
        last: list[Line] = []
        while dev.now() < deadline and steps < SETUP_STEPS:
            lines = await dev.read()
            last = lines
            flows.check_account(lines)
            notice = denial(lines)
            if notice:
                dev.snapshot(f"page_create_denied_{int(time.time())}")
                raise PageDenied(notice)
            if any(match(lines, text) for text in REFUSED):
                dev.snapshot(f"page_create_refused_{int(time.time())}")
                raise StepFailed(f"Facebook refused the Page: {texts(lines, 8)}")
            if any(match(lines, text) for text in NAME_ERRORS):
                dev.snapshot(f"page_create_name_refused_{int(time.time())}")
                raise StepFailed(f"Facebook did not take the Page name: {texts(lines, 8)}")
            header = page_header(lines, dev.width)
            if header and same_name(header.get("name") or "", self.name):
                self.log(event="page_create", step="page profile", name=header.get("name"))
                return True
            # Not the name alone: the create form still shows it in its field.
            if any(match(lines, text) for text in MADE):
                seen = True
            if await self.choose_creator(lines):
                steps += 1
                continue
            offer = next((text for text in SWITCH_OFFER if match(lines, text, exact=True)), None)
            if offer:
                self.log(event="page_create", step="switch offer", tap=offer)
                await dev.tap(match(lines, offer, exact=True))
                await dev.settle(timeout=4.0)
                steps += 1
                continue
            skip = next((text for text in SKIP if match(lines, text, exact=True)), None)
            if skip:
                self.log(event="page_create", step="setup", tap=skip, screen=texts(lines, 3))
                await dev.tap(match(lines, skip, exact=True))
                await dev.settle(timeout=2.5)
                steps += 1
                continue
            if await flows.close_interruption(lines):
                continue
            if seen and feed_bar(lines):
                return True  # back on the feed after the last step
            await dev.sleep(1.0)
        self.log(event="page_create", step="setup", note="ended without the Page's header", screen=texts(last, 8))
        return seen

    # --- switching ----------------------------------------------------------------------------
    async def acting_as_page(self) -> bool:
        """The account's own profile is the new Page's."""
        flows, dev = self.flows, self.dev
        try:
            await flows.discard_until_feed()
            await flows.open_profile()
            await flows.profile_to_top()
            await dev.settle(timeout=2.0)
            header = page_header(await dev.read(), dev.width)
        except StepFailed as missed:
            self.log(event="page_create", step="check profile", reason=str(missed)[:200])
            return False
        name = (header or {}).get("name") or ""
        self.log(event="page_create", step="check profile", name=name or None)
        return same_name(name, self.name)

    async def switch_from_menu(self) -> bool:
        """The menu lists the person's profiles at its top, or behind See all profiles: the new Page's row
        switches into it."""
        dev = self.dev
        lines = await self.open_menu()
        row = next((line for line in lines if same_name(line.text, self.name)), None)
        if row is None:
            more = next((text for text in SEE_ALL_PROFILES if match(lines, text)), None)
            arrow = self.switcher_arrow(lines)
            if more is not None:
                await dev.tap(match(lines, more))
            elif arrow is not None:
                # The profile switcher sits behind the ∨ beside the person's name.
                self.log(event="page_create", step="switch", note="profile switcher arrow")
                await dev.tap(arrow)
            else:
                self.log(event="page_create", step="switch", note="no profile list in the menu", screen=texts(lines, 6))
                return False
            await dev.settle(timeout=2.5)
            lines = await dev.read()
            dev.snapshot("page_create_profiles")
            row = next((line for line in lines if same_name(line.text, self.name)
                        and not match([line], CREATE_IN_MENU)), None)
        if row is None:
            dev.snapshot(f"page_create_no_switch_row_{int(time.time())}")
            self.log(event="page_create", step="switch", note="the new Page is not listed", screen=texts(lines, 8))
            return False
        self.log(event="page_create", step="switch", tap=row.text)
        await dev.tap(row.point)
        try:
            await self.flows.wait_for("switching", SWITCHED + ["What's on your mind?", "facebook"], timeout=40,
                                      evidence=False)
        except StepFailed:
            pass
        await dev.settle(quiet=2.0, timeout=8.0)
        return True

    async def switch_into_page(self) -> bool:
        if await self.acting_as_page():
            return True
        if not await self.switch_from_menu():
            return False
        return await self.acting_as_page()

    # --- the whole run ------------------------------------------------------------------------
    async def run(self) -> tuple[str, str, bool]:
        """(outcome, stage, switched)."""
        if await self.open_pages() == "pages":
            await self.start_create()
        else:
            await self.continue_from_menu()
        await self.enter_name()
        await self.choose_category()
        await self.press_create()
        if self.dry_run:
            return "would_create", "before create", False
        made = await self.finish_setup()
        try:
            switched = await self.switch_into_page()
        except StepFailed as missed:
            if not made:
                raise
            # The Page was seen, so a screen in the way of the switch does not make its creation uncertain
            # (Maple Valley Report, December 2026: its header showed, then the switch stalled on an intro).
            self.log(event="page_create", step="switch", note="failed after the Page was seen", reason=str(missed)[:200])
            switched = False
        if switched:
            self.dev.snapshot("page_create_done")
            return "created", "switched", True
        if made:
            self.dev.snapshot("page_create_made_not_switched")
            return "created", "created", False
        self.dev.snapshot(f"page_create_unseen_{int(time.time())}")
        return "uncertain", "after create", False

    async def leave(self) -> None:
        """Back to the feed from anywhere on the way."""
        dev = self.dev
        for _ in range(8):
            lines = await dev.read()
            if feed_bar(lines) and match(lines, "What's on your mind?"):
                return
            await dev.key(KEY_BACK)
            await dev.settle(timeout=2.0)


async def run_page_create(device, values: dict, log: Callable[..., None], dry_run: bool = False) -> dict:
    """Creates the Page in `values` (name, category) and switches into it. `completed` when the Page was
    created (or a rehearsal reached Create); `uncertain` when Create was tapped and the Page not seen;
    `blocked` when the account needs review; `failed` otherwise, with nothing created."""
    flows = Flows(device, log)
    dry_run = dry_run or values.get("dry_run") is True  # a rehearsal queued from Page Manager
    result: dict = {"status": "failed", "stage": "open", "page": "failed", "name": values.get("name"),
                    "category": values.get("category"), "switched": False, "create_tapped": False}
    begun = device.now()
    creator: PageCreator | None = None
    try:
        creator = PageCreator(flows, values, dry_run)
        await flows.open_feed()
        result["stage"] = "pages"
        outcome, stage, switched = await creator.run()
        result.update(page=outcome, stage=stage, switched=switched)
        result["status"] = "uncertain" if outcome == "uncertain" else "completed"
        if outcome == "uncertain":
            result["reason"] = "Create was tapped, but the new Page did not show; check the phone before trying again."
        elif outcome == "created" and not switched:
            result["reason"] = "The Page was created, but the account could not be switched into it."
    except AccountBlocked as blocked:
        result.update(status="blocked", reason=str(blocked), **blocked_fields(blocked))
    except ActingAsPage as page:
        # Nothing was made: the run is skipped, not failed, so it is not offered again as a retry.
        result.update(status="skipped", page="already_page", reason=str(page), using_page=page.page_name or None)
    except PageDenied as denied:
        # Facebook refused outright: nothing was made, so this is not uncertain, and a retry soon would not help.
        result.update(status="skipped", page="denied", reason=str(denied), notice=denied.notice)
    except (StepFailed, PhoneError, AdbError) as failure:
        result["reason"] = str(failure)[:400]
        device.snapshot(f"page_create_failed_{int(time.time())}")
    except Exception as failure:
        result["reason"] = f"{type(failure).__name__}: {failure}"[:400]
        device.snapshot(f"page_create_failed_{int(time.time())}")
    finally:
        tapped = bool(creator and creator.create_tapped)
        result["create_tapped"] = tapped
        if tapped and result["status"] == "failed":
            # A failure after Create may still have made the Page: never report it as nothing done.
            result.update(status="uncertain", page="uncertain")
        result["seconds"] = round(device.now() - begun)
        log(event=result["status"], stage=result["stage"], outcome=result["page"], switched=result["switched"],
            reason=result.get("reason"))
        try:
            if creator:
                await creator.leave()
            await device.key(KEY_HOME)
        except Exception as error:
            log(event="home_failed", reason=str(error)[:200])
    return result
