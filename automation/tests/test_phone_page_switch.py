"""Switch to Page on a phone: an account on a Page is left as it is; one on the person's profile takes the
switcher's first Page."""
import asyncio

import pytest

from phone import flows as flows_module
from phone.flows import StepFailed
from phone.page_switch import PageSwitcher, card_pages, menu_acting_as, page_rows, run_page_switch, sheet_bottom, switcher_rows
from phone.screen import Line, personal_header
from warming_options import normalize_warming_options


class Device:
    width, height = 1080, 2274

    def __init__(self):
        self.clock, self.keys, self.snapshots = 0.0, [], []

    def now(self):
        self.clock += 1.0
        return self.clock

    def snapshot(self, name):
        self.snapshots.append(name)

    async def key(self, code):
        self.keys.append(code)


async def nothing(*_, **__):
    return None


def patch(monkeypatch, kinds, switched_to="Lens News"):
    """`kinds`: what acting_as answers, in turn. Returns the list of switch taps made."""
    answers = list(kinds)
    switches = []

    async def acting_as(self, step="check", keep_open=False):
        kind = answers.pop(0)
        return kind, ({"kind": "page", "name": "Lens News", "followers": 120} if kind == "page" else None)

    async def switch_to_first_page(self):
        switches.append(True)
        return switched_to

    monkeypatch.setattr(flows_module.Flows, "open_feed", nothing)
    monkeypatch.setattr(PageSwitcher, "acting_as", acting_as)
    monkeypatch.setattr(PageSwitcher, "switch_to_first_page", switch_to_first_page)
    monkeypatch.setattr(PageSwitcher, "leave", nothing)
    return switches


def test_an_account_already_on_a_page_is_done_without_switching(monkeypatch):
    switches = patch(monkeypatch, ["page"])
    result = asyncio.run(run_page_switch(Device(), lambda **_: None))
    assert result["status"] == "completed" and result["page"] == "already_page"
    assert result["account_snapshot"]["name"] == "Lens News" and result["switched"] is False
    assert switches == []


def test_an_account_on_the_profile_switches_and_the_page_header_confirms_it(monkeypatch):
    switches = patch(monkeypatch, ["profile", "page"])
    result = asyncio.run(run_page_switch(Device(), lambda **_: None))
    assert switches == [True]
    assert result["status"] == "completed" and result["page"] == "switched" and result["switched"] is True
    assert result["page_name"] == "Lens News"


def test_a_switch_that_leaves_the_account_on_the_profile_fails(monkeypatch):
    patch(monkeypatch, ["profile", "profile"])
    result = asyncio.run(run_page_switch(Device(), lambda **_: None))
    assert result["status"] == "failed" and "still acts as the person" in result["reason"]


def test_an_account_without_a_page_is_skipped(monkeypatch):
    patch(monkeypatch, ["profile"], switched_to=None)
    result = asyncio.run(run_page_switch(Device(), lambda **_: None))
    assert result["status"] == "skipped" and result["page"] == "no_page"


def test_an_unreadable_profile_never_taps_the_switcher(monkeypatch):
    switches = patch(monkeypatch, [None])
    result = asyncio.run(run_page_switch(Device(), lambda **_: None))
    assert result["status"] == "failed" and switches == []


def test_the_first_page_listed_is_taken_not_the_person_or_the_switchers_buttons():
    lines = [Line("Switch profile", (540.0, 1200.0)),
             Line("Tonia Angela", (300.0, 1350.0)), Line("3 notifications", (300.0, 1395.0)),
             Line("XRT Globe", (300.0, 1500.0)), Line("Page · News", (300.0, 1545.0)),
             Line("Daily Lens", (300.0, 1650.0)),
             Line("Create new profile or Page", (300.0, 1800.0)), Line("Log into another account", (300.0, 1950.0))]
    rows = switcher_rows(lines, "Tonia Angela", 1240, 2200)
    assert [row.text for row in rows] == ["XRT Globe", "Daily Lens"]
    assert switcher_rows(lines[:3] + lines[6:], "Tonia Angela", 1240, 2200) == []


def test_a_friends_count_marks_a_personal_profile():
    assert personal_header([Line("512 friends", (300.0, 900.0))])
    assert not personal_header([Line("1.2K followers · 16 following", (300.0, 900.0))])


def test_switch_page_is_a_warming_option():
    assert normalize_warming_options({"switch_page": True})["switch_page"] is True
    with pytest.raises(ValueError):
        normalize_warming_options({"switch_page": "yes"})


# The ☰ menu's top as OCR reads it, from real December 2026 screenshots (1080 px wide).
PERSON_MENU = [Line("12:42", (110.0, 64.0)), Line("Sean Daniel", (319.0, 261.0)),
               Line("Create Facebook Page", (416.0, 419.0)), Line("Friends (0 online)", (300.0, 595.0)),
               Line("Creator Dashboard", (311.0, 720.0)), Line("Meta AI", (215.0, 846.0)), Line("Saved", (201.0, 971.0)),
               Line("Memories", (236.0, 1099.0)), Line("See more", (481.0, 1271.0)), Line("Help and support", (300.0, 1421.0))]
PAGE_MENU = [Line("10:29", (110.0, 64.0)), Line("Local Report", (328.0, 261.0)), Line("9+", (722.0, 228.0)),
             Line("Your shortcuts", (160.0, 405.0)), Line("Local Rep...", (116.0, 670.0)),
             Line("Creator Dashboard", (311.0, 812.0)), Line("Saved", (201.0, 938.0)), Line("Memories", (236.0, 1064.0)),
             Line("Groups", (212.0, 1190.0)), Line("See more", (481.0, 1363.0)), Line("Help and support", (300.0, 1513.0))]


def test_the_menu_tells_a_person_from_a_page():
    assert menu_acting_as(PERSON_MENU) == "profile"
    assert menu_acting_as(PAGE_MENU) == "page"
    # A person's menu scrolled past its top card still shows the Friends row.
    assert menu_acting_as(PERSON_MENU[3:]) == "profile"
    assert menu_acting_as([Line("facebook", (300.0, 160.0)), Line("What's on your mind?", (500.0, 300.0))]) is None


# Limandau Tanamal's menu, December 2026: acting as himself, with a Page in his shortcuts, but no Friends row
# and no "Create Facebook Page". Two runs took him for the Page and tapped nothing.
LIMANDAU_MENU = [Line("4:54", (64.0, 50.0)), Line("Limandau Tanamal", (380.0, 234.0)), Line("9+", (722.0, 205.0)),
                 Line("Your shortcuts", (190.0, 380.0)), Line("Perfect ...", (100.0, 648.0)),
                 Line("Meta AI", (210.0, 763.0)), Line("Marketplace", (240.0, 920.0)), Line("Groups", (200.0, 1077.0)),
                 Line("Events", (190.0, 1235.0)), Line("Memories", (220.0, 1393.0)), Line("See more", (481.0, 1543.0)),
                 Line("Help and support", (300.0, 1702.0))]


def test_a_person_whose_menu_lists_marketplace_is_never_taken_for_a_page():
    assert menu_acting_as(LIMANDAU_MENU) == "profile"
    assert menu_acting_as(PAGE_MENU) == "page"


def test_a_person_without_a_friends_row_still_opens_the_switcher(monkeypatch):
    switcher = switcher_on(SwitchDevice([LIMANDAU_MENU]), monkeypatch)
    assert switcher.switcher_arrow(LIMANDAU_MENU) == (842, 234.0)
    assert switcher.switcher_arrow(PAGE_MENU) is None


# Supusepa Matung's menu, December 2026: the tab bar above a "Menu" title pushes the top card down, the name
# below where the band used to end (340), with a Page icon badged "3" and the ∨ beside it. Five runs stopped
# with "no profile switcher in the menu".
TAB_BAR_MENU = [Line("3:19", (60.0, 53.0)), Line("9+", (301.0, 142.0)), Line("Menu", (134.0, 283.0)),
                Line("Q", (997.0, 283.0)), Line("Supusepa Matung", (377.0, 474.0)), Line("3", (840.0, 440.0)),
                Line("V", (956.0, 474.0)), Line("Your shortcuts", (188.0, 622.0)), Line("MediaSp...", (120.0, 892.0)),
                Line("Groups", (222.0, 1006.0)), Line("Memories", (246.0, 1163.0)), Line("Saved", (211.0, 1321.0)),
                Line("Reels", (207.0, 1478.0)), Line("Marketplace", (266.0, 1636.0)), Line("See more", (538.0, 1789.0)),
                Line("Help and support", (306.0, 1950.0))]


def test_a_menu_under_the_tab_bar_names_the_person_and_finds_the_switcher(monkeypatch):
    assert menu_acting_as(TAB_BAR_MENU) == "profile"
    switcher = switcher_on(SwitchDevice([TAB_BAR_MENU]), monkeypatch)
    switcher.note_menu_name(TAB_BAR_MENU)
    assert switcher.menu_name == "Supusepa Matung"   # not "Your shortcuts" or a shortcut's label
    assert switcher.switcher_arrow(TAB_BAR_MENU) == (956.0, 474.0)   # the ∨ OCR read, not the Page icon at 842


def test_the_name_band_stops_at_your_shortcuts():
    from phone.page_create import menu_profile_name
    below = [Line("Menu", (134.0, 283.0)), Line("Your shortcuts", (188.0, 622.0)), Line("Groups", (222.0, 1006.0))]
    assert menu_profile_name(below, 180, 340, 150, 782) == ""   # no name in the card: nothing below the heading
    assert menu_profile_name(PAGE_MENU, 180, 340, 150, 782) == "Local Report"


def test_a_page_verdict_is_read_again_and_a_late_person_row_wins(monkeypatch):
    """The menu first read while loading looks like a Page's; read once more, it shows the Friends row."""
    loading = [line for line in PERSON_MENU if line.text not in ("Create Facebook Page", "Friends (0 online)")]
    dev = SwitchDevice([loading, PERSON_MENU])
    dev.snapshot = lambda name: None
    switcher = switcher_on(dev, monkeypatch)
    switcher.person_name, switcher.open_menu_lines = "", None
    kind, header = asyncio.run(switcher.acting_as("check", keep_open=True))
    assert (kind, header) == ("profile", None)
    assert switcher.open_menu_lines == PERSON_MENU


def test_a_person_in_professional_mode_is_never_taken_for_a_page():
    """Their profile shows "N followers · N following" and no friends, like a Page; the menu does not."""
    menu = [line for line in PERSON_MENU if line.text != "Friends (0 online)"]
    assert menu_acting_as(menu) == "profile"


def test_the_pages_name_comes_from_the_menu_when_the_profile_shows_only_its_count(monkeypatch):
    """Tonia Angela's run, December 2026: the profile stopped with "0 followers · 0 following" at its top."""
    switcher = PageSwitcher.__new__(PageSwitcher)
    switcher.menu_name = "XRT Globe"

    class Dev:
        width = 1080

        async def settle(self, **_):
            pass

        async def read(self):
            return [Line("0 followers · 0 following", (540.0, 142.0)), Line("Business Dashboard", (330.0, 422.0))]

        def snapshot(self, name):
            pass

    class FakeFlows:
        async def open_profile(self, **_):
            pass

        async def profile_to_top(self):
            return True

        async def discard_until_feed(self):
            pass

    switcher.flows, switcher.dev, switcher.log = FakeFlows(), Dev(), lambda **_: None
    header = asyncio.run(switcher.page_profile_header())
    assert header == {"kind": "page", "followers": 0, "name": "XRT Globe"}


def test_the_menus_own_rows_are_never_taken_for_a_page():
    """With no switcher title recognised, the menu can still be read: its rows are not Pages."""
    assert switcher_rows(PERSON_MENU, "Sean Daniel", 150, 2200) == []
    moved = [Line(line.text, (line.point[0], line.point[1] + 300)) for line in PERSON_MENU]
    assert switcher_rows(moved, "Sean Daniel", 150, 2200) == []


def test_lines_still_where_the_menu_had_them_are_left_out_but_the_sheets_rows_are_kept():
    behind = [Line("Daily Rides", (300.0, 700.0))]   # a group shortcut in the menu, under the switcher sheet
    sheet = behind + [Line("Sean Daniel", (300.0, 1500.0)), Line("XRT Globe", (300.0, 1650.0))]
    assert [row.text for row in switcher_rows(sheet, "Sean Daniel", 150, 2200, menu=behind)] == ["XRT Globe"]


class SwitchDevice:
    """Shows `screens` in turn (keeping the last) and records taps; 1080 px wide."""
    width, height = 1080, 2274

    def __init__(self, screens):
        self.screens, self.taps = list(screens), []

    def pt(self, x, y):
        return x, y

    def snapshot(self, name):
        pass

    async def read(self):
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    async def tap(self, point):
        self.taps.append(point)

    async def settle(self, **_):
        pass


def switcher_on(dev, monkeypatch):
    switcher = PageSwitcher.__new__(PageSwitcher)
    switcher.flows, switcher.dev, switcher.log, switcher.menu_name = None, dev, lambda **_: None, ""

    async def open_menu(self):
        return await self.dev.read()
    monkeypatch.setattr(PageSwitcher, "open_menu", open_menu)
    return switcher


def test_an_arrow_tap_that_opens_nothing_is_no_page_and_taps_nothing_else(monkeypatch):
    dev = SwitchDevice([PERSON_MENU, PERSON_MENU])
    switcher = switcher_on(dev, monkeypatch)
    assert asyncio.run(switcher.switch_to_first_page()) is None
    assert len(dev.taps) == 1   # the ∨ only


def test_a_switcher_with_only_the_person_is_no_page(monkeypatch):
    sheet = PERSON_MENU[:2] + [Line("Switch profile", (540.0, 1300.0)), Line("Sean Daniel", (300.0, 1450.0)),
                               Line("Create new profile or Page", (300.0, 1600.0))]
    dev = SwitchDevice([PERSON_MENU, sheet])
    switcher = switcher_on(dev, monkeypatch)
    assert asyncio.run(switcher.switch_to_first_page()) is None
    assert len(dev.taps) == 1


# Antionette Millie's menu, December 2026: a person who already has a Page sees no "Create Facebook Page";
# the top card shows the Page's round icon (with a badge) and the ∨.
PERSON_WITH_PAGE_MENU = [
    Line("11:46", (110.0, 64.0)), Line("NEWS", (690.0, 212.0)), Line("Antionette Millie", (364.0, 236.0)),
    Line("3", (723.0, 204.0)),
    Line("Your shortcuts", (188.0, 384.0)), Line("NEWS", (115.0, 520.0)), Line("BREAKING", (100.0, 497.0)),
    Line("JZX Gaz...", (121.0, 654.0)), Line("Friends (0 online)", (313.0, 767.0)),
    Line("Creator Dashboard", (323.0, 925.0)), Line("Pages", (215.0, 1083.0)), Line("See more", (481.0, 1551.0)),
    Line("Help and support", (309.0, 1711.0))]


def test_a_person_who_already_has_a_page_opens_the_switcher_from_the_name_row(monkeypatch):
    assert menu_acting_as(PERSON_WITH_PAGE_MENU) == "profile"
    # The sheet as OCR read it, December 2026: no title, the dimmed menu behind it, and the Page logo's
    # own words ("NEWS", "BREAKING" read as "EVLEANING") beside the Page's name.
    sheet = PERSON_WITH_PAGE_MENU + [
        Line("db", (95.0, 925.0)), Line("Antionette Millie", (382.0, 1373.0)),
        Line("JZX Gazette", (341.0, 1517.0)), Line("EVLEANING", (137.0, 1515.0)), Line("NEWS", (137.0, 1545.0)),
        Line("3 notifications", (360.0, 1572.0)), Line("Page", (279.0, 1636.0)),
        Line("Create Facebook Page", (436.0, 1779.0)), Line("Go to Meta Account settings", (542.0, 1952.0)),
        Line("∞ Meta", (540.0, 2078.0))]
    dev = SwitchDevice([PERSON_WITH_PAGE_MENU, sheet, sheet])
    switcher = switcher_on(dev, monkeypatch)

    async def discard(*_, **__):
        pass
    switcher.flows = type("F", (), {"wait_for": discard})()
    assert asyncio.run(switcher.switch_to_first_page()) == "JZX Gazette"
    assert switcher.menu_name == "Antionette Millie"   # not the Page icon's "NEWS" beside it
    assert dev.taps[0] == (842, 236.0)   # the ∨ on the name row
    assert dev.taps[1] == (341.0, 1517.0)   # JZX Gazette, not the logo or the dimmed menu


# Munthe Tapilatu, December 2026: the tap on the Page's quick-switch icon switched straight into the Page and
# Facebook showed this instead of the switcher. The run waited for profile rows and called it a failure.
PAGE_INTRO_SCREEN = [Line("3:27", (85.0, 60.0)), Line("Skip", (1010.0, 182.0)),
                     Line("Introducing Feed specifically for", (540.0, 1093.0)), Line("FirstLight Media", (540.0, 1162.0)),
                     Line("Interact as your Page within a dedicated space", (540.0, 1240.0)),
                     Line("that's separate from your profile.", (540.0, 1292.0)),
                     Line("Back", (115.0, 2249.0)), Line("Next", (622.0, 2249.0))]
FEED = [Line("facebook", (300.0, 160.0)), Line("What's on your mind?", (500.0, 300.0))]


def test_a_menu_title_layout_without_a_read_arrow_aims_at_the_right_edge(monkeypatch):
    unread = [line for line in TAB_BAR_MENU if line.text != "V"]   # OCR missed the ∨ (profile_396, second run)
    switcher = switcher_on(SwitchDevice([unread]), monkeypatch)
    assert switcher.switcher_arrow(unread) == (960, 474.0)   # not the Page icon's badge at 842
    assert switcher.switcher_arrow(LIMANDAU_MENU) == (842, 234.0)   # no "Menu" title: as before


def test_the_page_intro_names_its_page():
    from phone.page_switch import page_intro
    assert page_intro(PAGE_INTRO_SCREEN) == "FirstLight Media"
    assert page_intro([Line("Introducing Feed specifically for DailyVox", (540.0, 1093.0))]) == "DailyVox"
    assert page_intro([Line("Interact as your Page within a dedicated", (540.0, 1240.0))]) == ""
    assert page_intro(FEED) is None
    assert page_intro(TAB_BAR_MENU) is None


def test_a_tap_that_lands_on_the_page_intro_is_a_switch_and_skips_it(monkeypatch):
    dev = SwitchDevice([TAB_BAR_MENU, PAGE_INTRO_SCREEN, FEED])
    switcher = switcher_on(dev, monkeypatch)
    assert asyncio.run(switcher.switch_to_first_page()) == "FirstLight Media"
    assert dev.taps == [(956.0, 474.0), (1010.0, 182.0)]   # the ∨, then Skip: no profile row guessed


def test_the_page_intro_after_a_switcher_row_is_skipped(monkeypatch):
    sheet = [Line("Switch profile", (540.0, 1300.0)), Line("Supusepa Matung", (300.0, 1450.0)),
             Line("MediaSpot", (300.0, 1600.0)), Line("Page", (300.0, 1650.0)),
             Line("Create new profile or Page", (300.0, 1800.0))]
    dev = SwitchDevice([TAB_BAR_MENU, sheet, sheet, PAGE_INTRO_SCREEN, PAGE_INTRO_SCREEN, FEED])
    switcher = switcher_on(dev, monkeypatch)

    class Flows:
        async def wait_for(self, *_args, **_kwargs):
            return None
    switcher.flows = Flows()
    assert asyncio.run(switcher.switch_to_first_page()) == "MediaSpot"
    assert dev.taps[-1] == (1010.0, 182.0)   # Skip on the intro


def test_a_page_menu_has_no_switcher_arrow_to_guess(monkeypatch):
    switcher = switcher_on(SwitchDevice([PAGE_MENU]), monkeypatch)
    assert switcher.switcher_arrow(PAGE_MENU) is None
    assert switcher.switcher_arrow(PERSON_MENU) == (842, 263.0)


# Caryn Theresa's menu and switcher, December 2026: a person with no Page. The sheet has no title and lists only
# her (✓), "Create Facebook Page" and "Go to Meta Account settings"; the dimmed menu behind it was read with a
# typo ("Settinas and privacy"), so it matched neither the ignore list nor the menu read before.
CARYN_MENU = [
    Line("12:51", (64.0, 50.0)), Line("Caryn Theresa", (345.0, 234.0)), Line("Create Facebook Page", (414.0, 392.0)),
    Line("Friends (0 online)", (302.0, 565.0)), Line("Creator Dashboard", (314.0, 691.0)), Line("Meta Al", (217.0, 817.0)),
    Line("Saved", (201.0, 941.0)), Line("Memories", (236.0, 1067.0)), Line("See more", (481.0, 1240.0)),
    Line("Help and support", (298.0, 1389.0)), Line("Settings and privacy", (305.0, 1503.0))]
CARYN_SHEET = CARYN_MENU[:-1] + [
    Line("Settinas and privacy", (305.0, 1503.0)), Line("Caryn Theresa", (355.0, 1687.0)),
    Line("Create Facebook Page", (435.0, 1854.0)), Line("Go to Meta Account settings", (540.0, 2026.0)),
    Line("∞ Meta", (550.0, 2152.0))]


def test_a_person_with_no_page_is_no_page_and_the_dimmed_menu_is_never_tapped(monkeypatch):
    dev = SwitchDevice([CARYN_MENU, CARYN_SHEET])
    switcher = switcher_on(dev, monkeypatch)
    assert asyncio.run(switcher.switch_to_first_page()) is None
    assert len(dev.taps) == 1   # the ∨ only


def test_without_the_sheets_own_row_nothing_is_tapped(monkeypatch):
    """The sheet's row for the person unread (cut off, or OCR missed it): its list can't be told from the menu."""
    blind = [line for line in CARYN_SHEET if line.point[1] < 1600 or line.text != "Caryn Theresa"]
    dev = SwitchDevice([CARYN_MENU, blind])
    switcher = switcher_on(dev, monkeypatch)
    with pytest.raises(StepFailed):
        asyncio.run(switcher.switch_to_first_page())
    assert len(dev.taps) == 1


def test_a_switcher_still_loading_is_read_again_until_it_lists_the_pages(monkeypatch):
    """Lindsay Mary, December 2026: the sheet showed only a spinner at the first read, over the dimmed menu."""
    spinner = [line for line in PERSON_WITH_PAGE_MENU if line.point[1] < 1300]
    dev = SwitchDevice([PERSON_WITH_PAGE_MENU, spinner, spinner, ANTIONETTE_SHEET])
    switcher = switcher_on(dev, monkeypatch)

    async def discard(*_, **__):
        pass
    switcher.flows = type("F", (), {"wait_for": discard})()
    assert asyncio.run(switcher.switch_to_first_page()) == "JZX Gazette"
    assert dev.taps[1] == (341.0, 1517.0)


def test_a_switcher_that_never_loads_taps_nothing(monkeypatch):
    spinner = [line for line in CARYN_MENU if line.point[1] < 1100]   # the sheet covers the lower third
    dev = SwitchDevice([CARYN_MENU, spinner])
    switcher = switcher_on(dev, monkeypatch)
    with pytest.raises(StepFailed):
        asyncio.run(switcher.switch_to_first_page())
    assert len(dev.taps) == 1


def test_the_list_stops_at_the_sheets_buttons():
    assert sheet_bottom(CARYN_SHEET, 1667, 2194) == 1854.0
    assert sheet_bottom(CARYN_MENU, 1667, 2194) == 2194


ANTIONETTE_SHEET = PERSON_WITH_PAGE_MENU + [
    Line("db", (95.0, 925.0)), Line("Antionette Millie", (382.0, 1373.0)),
    Line("JZX Gazette", (341.0, 1517.0)), Line("EVLEANING", (137.0, 1515.0)), Line("NEWS", (137.0, 1545.0)),
    Line("3 notifications", (360.0, 1572.0)), Line("Page", (279.0, 1636.0)),
    Line("Create Facebook Page", (436.0, 1779.0)), Line("Go to Meta Account settings", (542.0, 1952.0)),
    Line("∞ Meta", (540.0, 2078.0))]


def test_only_rows_tagged_as_a_page_are_tapped():
    rows = [Line("XRT Globe", (300.0, 1500.0)), Line("Other Profile", (300.0, 1650.0)), Line("Daily Lens", (300.0, 1800.0))]
    lines = rows + [Line("Page · News", (300.0, 1545.0)), Line("3 notifications", (300.0, 1695.0)),
                    Line("Page", (250.0, 1860.0))]
    # A second personal profile shows notifications too: only the Page tag counts.
    assert [row.text for row in page_rows(rows, lines)] == ["XRT Globe", "Daily Lens"]
    assert page_rows(rows, rows) == []


def test_the_switcher_opens_from_the_checks_menu_without_reopening_it(monkeypatch):
    dev = SwitchDevice([ANTIONETTE_SHEET])
    switcher = switcher_on(dev, monkeypatch)

    async def no_reopen(self):
        raise AssertionError("the menu was opened again")
    monkeypatch.setattr(PageSwitcher, "open_menu", no_reopen)
    switcher.open_menu_lines = PERSON_WITH_PAGE_MENU
    opened = asyncio.run(switcher.open_switcher())
    assert opened is not None and dev.taps == [(842, 236.0)]
    assert switcher.open_menu_lines is None   # used once


class MenuDevice(SwitchDevice):
    def __init__(self, screens):
        super().__init__(screens)
        self.keys = []

    async def key(self, code):
        self.keys.append(code)


def test_the_menu_closes_with_one_back_when_the_feed_shows():
    feed = [Line("facebook", (150.0, 160.0)), Line("What's on your mind?", (500.0, 300.0))]
    dev = MenuDevice([feed])
    switcher = PageSwitcher.__new__(PageSwitcher)
    fallbacks = []

    async def discard():
        fallbacks.append(True)
    switcher.dev, switcher.flows = dev, type("F", (), {"discard_until_feed": staticmethod(discard)})()
    asyncio.run(switcher.close_menu())
    assert len(dev.keys) == 1 and fallbacks == []
    # Still not the feed after Back: the full way back is taken.
    switcher.dev = MenuDevice([PERSON_MENU])
    asyncio.run(switcher.close_menu())
    assert fallbacks == [True]


def test_the_pages_name_comes_from_the_menu_and_its_profile_is_opened_only_without_one(monkeypatch):
    switcher = PageSwitcher.__new__(PageSwitcher)
    visits = []

    async def header(self):
        visits.append(True)
        return {"kind": "page", "name": "From Profile", "followers": 5}
    monkeypatch.setattr(PageSwitcher, "page_profile_header", header)
    switcher.person_name, switcher.menu_name = "Antionette Millie", "JZX Gazette"
    assert asyncio.run(switcher.page_snapshot()) == {"kind": "page", "name": "JZX Gazette"} and visits == []
    switcher.menu_name = "Antionette Millie"   # a menu read mid-switch: never recorded as the Page's name
    assert asyncio.run(switcher.page_snapshot())["name"] == "From Profile"
    switcher.menu_name = ""
    assert asyncio.run(switcher.page_snapshot())["name"] == "From Profile" and len(visits) == 2


# Yvonne Stacy's menu and switcher, December 2026: her Page, The Express Desk, sits in her card between her
# row and "Create Facebook Page" with no "Page" chip under it; the run skipped her as having no Page.
YVONNE_MENU = [
    Line("11:12", (64.0, 50.0)), Line("Yvonne Stacy", (336.0, 236.0)), Line("Your shortcuts", (188.0, 380.0)),
    Line("The Expre...", (115.0, 642.0)), Line("Friends (0 online)", (300.0, 780.0)),
    Line("Creator Dashboard", (315.0, 908.0))]
YVONNE_SHEET = YVONNE_MENU + [
    Line("Yvonne Stacy", (350.0, 1149.0)), Line("The Express Desk", (389.0, 1316.0)),
    Line("Create Facebook Page", (434.0, 1485.0)), Line("Other profiles", (167.0, 1632.0)),
    Line("Add WhatsApp", (365.0, 1781.0)), Line("Go to Meta Account settings", (540.0, 1952.0)),
    Line("∞ Meta", (540.0, 2078.0))]


def test_a_page_without_a_page_chip_in_the_persons_card_is_switched_into(monkeypatch):
    dev = SwitchDevice([YVONNE_MENU, YVONNE_SHEET, YVONNE_SHEET])
    switcher = switcher_on(dev, monkeypatch)

    async def discard(*_, **__):
        pass
    switcher.flows = type("F", (), {"wait_for": discard})()
    assert asyncio.run(switcher.switch_to_first_page()) == "The Express Desk"
    assert dev.taps[1] == (389.0, 1316.0)   # the Page, never "Add WhatsApp" under "Other profiles"


def test_untagged_rows_count_only_in_a_card_that_create_facebook_page_closes():
    rows = [Line("Second Profile", (389.0, 1316.0))]
    closed = rows + [Line("Create Facebook Page", (434.0, 1485.0))]
    assert [row.text for row in card_pages(rows, closed, 1485.0)] == ["Second Profile"]
    other = rows + [Line("Create new profile or Page", (434.0, 1485.0))]
    assert card_pages(rows, other, 1485.0) == []
    assert card_pages(rows, closed, 2194.0) == []   # the list ran to the screen's foot, not to the button


# The Global Current's menu, December 2026, right after Daniella Andrea switched into it: a Page whose menu
# lists Marketplace beside its Business Dashboard. The run took it for the person and called the switch failed.
TGC_MENU = [
    Line("4:40", (64.0, 50.0)), Line("9+", (723.0, 204.0)), Line("The Global Current", (389.0, 236.0)),
    Line("Your shortcuts", (162.0, 380.0)), Line("The Globa...", (115.0, 642.0)),
    Line("Business Dashboard", (330.0, 782.0)), Line("Marketplace", (259.0, 908.0)), Line("Saved", (201.0, 1034.0)),
    Line("Memories", (236.0, 1159.0)), Line("Groups", (211.0, 1285.0)), Line("See more", (481.0, 1457.0)),
    Line("Help and support", (300.0, 1606.0))]


def test_a_page_whose_menu_lists_marketplace_is_still_a_page():
    assert menu_acting_as(TGC_MENU) == "page"
    # A person's menu with Marketplace and a Creator Dashboard stays the person's (Limandau Tanamal).
    person = [line for line in TGC_MENU if line.text != "Business Dashboard"] + [Line("Creator Dashboard", (330.0, 782.0))]
    assert menu_acting_as(person) == "profile"


def test_a_menu_naming_the_tapped_page_confirms_the_switch(monkeypatch):
    answers = ["profile", "profile"]

    async def acting_as(self, step="check", keep_open=False):
        kind = answers.pop(0)
        if step == "check":
            self.person_name = self.menu_name = "Daniella Andrea"
        else:
            self.person_name = self.menu_name = "The Global Current"
        return kind, None

    async def switch_to_first_page(self):
        return "The Global Current"

    monkeypatch.setattr(flows_module.Flows, "open_feed", nothing)
    monkeypatch.setattr(PageSwitcher, "acting_as", acting_as)
    monkeypatch.setattr(PageSwitcher, "switch_to_first_page", switch_to_first_page)
    monkeypatch.setattr(PageSwitcher, "leave", nothing)
    result = asyncio.run(run_page_switch(Device(), lambda **_: None))
    assert result["status"] == "completed" and result["page"] == "switched"
    assert result["page_name"] == "The Global Current"


def test_a_menu_still_naming_the_person_after_the_tap_is_not_a_switch(monkeypatch):
    answers = ["profile", "profile"]

    async def acting_as(self, step="check", keep_open=False):
        self.person_name = self.menu_name = "Daniella Andrea"
        return answers.pop(0), None

    async def switch_to_first_page(self):
        return "The Global Current"

    monkeypatch.setattr(flows_module.Flows, "open_feed", nothing)
    monkeypatch.setattr(PageSwitcher, "acting_as", acting_as)
    monkeypatch.setattr(PageSwitcher, "switch_to_first_page", switch_to_first_page)
    monkeypatch.setattr(PageSwitcher, "leave", nothing)
    assert asyncio.run(run_page_switch(Device(), lambda **_: None))["status"] == "failed"
