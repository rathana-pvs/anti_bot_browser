"""Create Page on a phone: reading Page names and category suggestions, and never calling a tapped Create failed."""
import asyncio

import pytest

from phone.flows import StepFailed
from phone.page_create import (PageCreator, button_enabled, category_suggestion, create_button_line, menu_target,
                               pick_category, run_page_create, same_name)
from phone.screen import Line, match


def screen(*texts, top=300.0):
    return [Line(text, (300.0, top + 100 * i)) for i, text in enumerate(texts)]


def test_page_names_match_across_ocr_slips_and_cut_headers():
    assert same_name("Daily Lens", "DailyLens")
    assert same_name("Daily Lens News & Media", "Daily Lens News &")
    assert same_name("Insight Lens", "lnsight Lens")
    assert not same_name("Daily Lens", "Weekly Notes")
    assert not same_name("", "Daily Lens")


def test_the_category_suggestion_is_the_one_that_reads_it():
    lines = screen("Search categories", "Digital creator", "Digital creator", "Video creator", top=400)
    lines[1] = Line("Digital creator", (300.0, 400.0))  # the field, now holding the typed text
    chosen = pick_category(lines, "Digital creator", below=440, limit=1600)
    assert chosen is not None and chosen.point[1] == 600.0


def test_a_close_suggestion_is_taken_when_none_reads_it_exactly():
    lines = screen("Category", "News & media website", "Media/news company", top=400)
    assert pick_category(lines, "news media", below=440, limit=1600).text == "News & media website"
    assert pick_category(lines, "Restaurant", below=440, limit=1600) is None


def test_the_menu_takes_pages_first_then_the_first_see_more():
    lines = screen("Your shortcuts", "Groups", "See more", "Help and support", "See more", top=400)
    assert menu_target(lines, 250, 2150) == ("see_more", (300.0, 600.0))
    assert menu_target(lines, 250, 2150, see_more=False) == ("", None)
    lines = screen("Pages 3", "See more", top=400)
    assert menu_target(lines, 250, 2150)[0] == "pages"
    assert menu_target(screen("Pages", top=2200), 250, 2150) == ("", None)   # under the bottom edge


def test_lines_that_only_mention_pages_are_not_the_shortcut():
    lines = screen("Pages you may like", "Liked Pages and profiles", "Meta Quest 3S", top=400)
    assert menu_target(lines, 250, 2150) == ("", None)


def test_a_plan_without_a_name_or_category_is_refused():
    class Flows:
        device = None
        log = staticmethod(lambda **_: None)
    with pytest.raises(StepFailed):
        PageCreator(Flows(), {"name": "Lens", "category": ""})


class Device:
    width, height = 1080, 2274

    def __init__(self):
        self.keys = []

    def now(self):
        return 0.0

    def snapshot(self, name):
        pass

    async def key(self, code):
        self.keys.append(code)


def test_a_failure_after_create_was_tapped_is_uncertain(monkeypatch):
    async def run(self):
        self.create_tapped = True
        raise StepFailed("setup: the screen froze")

    async def nothing(self):
        return None

    monkeypatch.setattr(PageCreator, "run", run)
    monkeypatch.setattr(PageCreator, "leave", nothing)
    from phone import flows
    monkeypatch.setattr(flows.Flows, "open_feed", nothing)
    result = asyncio.run(run_page_create(Device(), {"name": "Lens", "category": "Food"}, lambda **_: None))
    assert result["status"] == "uncertain" and result["page"] == "uncertain" and result["create_tapped"] is True


def test_a_failure_before_create_is_failed(monkeypatch):
    async def run(self):
        raise StepFailed("menu: no Pages shortcut")

    async def nothing(self):
        return None

    monkeypatch.setattr(PageCreator, "run", run)
    monkeypatch.setattr(PageCreator, "leave", nothing)
    from phone import flows
    monkeypatch.setattr(flows.Flows, "open_feed", nothing)
    result = asyncio.run(run_page_create(Device(), {"name": "Lens", "category": "Food"}, lambda **_: None))
    assert result["status"] == "failed" and result["create_tapped"] is False and "Pages shortcut" in result["reason"]


def test_without_a_profile_list_the_switch_goes_through_the_arrow_beside_the_name(monkeypatch):
    menu = screen("Tonia Angela", "Create Facebook Page", "Friends (0 online)", top=236)
    switcher = [Line("Tonia Angela", (300.0, 1500.0)), Line("XRT Globe", (300.0, 1650.0))]

    class Dev(Device):
        def __init__(self):
            super().__init__()
            self.taps, self.screens = [], [switcher]

        def pt(self, x, y):
            return x, y

        async def read(self):
            return self.screens[0]

        async def tap(self, point):
            self.taps.append(point)

        async def settle(self, **_):
            return None

    dev = Dev()

    class Flows:
        device = dev
        log = staticmethod(lambda **_: None)

        async def wait_for(self, *_args, **_kw):
            return "facebook", None, []

    creator = PageCreator(Flows(), {"name": "XRT Globe", "category": "News & media website"})

    async def open_menu(self):
        return menu

    monkeypatch.setattr(PageCreator, "open_menu", open_menu)
    assert asyncio.run(creator.switch_from_menu()) is True
    assert dev.taps == [(842, 336.0 - 156), (300.0, 1650.0)]


def test_the_typed_field_is_never_taken_for_the_suggestion():
    # One-screen form: the field (no placeholder found before typing) shows the typed text above its list.
    lines = screen("Choose a category", "News & media website", "News & media website", "Local service", top=580)
    lines[1] = Line("News & media website", (300.0, 816.0))   # the field
    lines[2] = Line("News & media website", (300.0, 962.0))   # the first suggestion
    chosen = category_suggestion(lines, "News & media website", None, 300, 40, 1100)
    assert chosen is not None and chosen.point[1] == 962.0
    # The field's place known from its placeholder: same answer.
    assert category_suggestion(lines, "News & media website", 820.0, 300, 40, 1100).point[1] == 962.0
    # The keyboard scrolled the form up after the field was measured: field and list moved above that spot.
    moved = [Line("News & media website", (300.0, 517.0)), Line("News & media website", (300.0, 664.0)),
             Line("Local service", (300.0, 780.0))]
    assert category_suggestion(moved, "News & media website", 816.0, 300, 40, 1100).point[1] == 664.0
    # Suggestions not listed yet: nothing to tap.
    assert category_suggestion(lines[:2], "News & media website", None, 300, 40, 1100) is None


def test_the_create_button_is_the_low_one_not_the_title():
    lines = [Line("Create", (540.0, 162.0)), Line("Choose a category", (300.0, 576.0)), Line("Create a Page", (540.0, 2070.0))]
    assert create_button_line(lines, 2274 * 0.45).text == "Create a Page"
    assert create_button_line(lines[:2], 2274 * 0.45) is None


def test_only_a_blue_create_button_counts_as_enabled():
    import numpy as np
    image = np.full((1280, 608, 3), 255, np.uint8)
    image[1080:1140, 25:583] = (255, 101, 6)       # BGR: Facebook blue
    image[1140:1190, 25:583] = (232, 228, 224)     # light grey (disabled)
    assert button_enabled(image, 1106)
    assert not button_enabled(image, 1165)
    assert not button_enabled(image, 600)          # white page


# --- an account acting as a Page, and a menu that closes or is covered (screens from real runs) ----------

PAGE_MODE_PAGES = screen("< Pages", "Invites", "Followed Pages", "Suggested Pages", "Manchester City",
                         "Discover Kizilsu", top=190)


def test_the_pages_screen_of_an_account_acting_as_a_page_has_no_create():
    from phone.page_create import pages_screen_as_page
    assert pages_screen_as_page(PAGE_MODE_PAGES)
    assert pages_screen_as_page(screen("< Pages", "Q", "Invites", "Followed Pages", "Suggested Pages",
                                       "You don't have any suggested Pages."))
    assert not pages_screen_as_page(screen("< Pages", "Create", "Invites", "Followed Pages", "Your Pages"))


def test_the_menu_names_the_page_in_use_not_its_badge_or_create():
    from phone.page_create import menu_profile_name
    menu = [Line("8:44", (100.0, 64.0)), Line("Local Report", (328.0, 261.0)), Line("9+", (722.0, 228.0)),
            Line("Your shortcuts", (160.0, 405.0))]
    assert menu_profile_name(menu, 180, 340, 150, 782) == "Local Report"
    person = [Line("Alberta Kathleen", (368.0, 261.0)), Line("Create Facebook Page", (416.0, 419.0))]
    assert menu_profile_name(person, 180, 340, 150, 782) == "Alberta Kathleen"
    assert menu_profile_name([Line("V", (840.0, 261.0))], 180, 340, 150, 782) == ""


def test_the_feed_is_told_apart_from_the_open_menu():
    from phone.page_create import menu_closed
    assert menu_closed(screen("facebook", "What's on your mind?", "Create story"))
    # The open menu: the feed's ☰ and first letters show at its right edge, never the logo with the composer.
    assert not menu_closed(screen("Alberta Kathleen", "Create Facebook Page", "Friends (0 online)", "See more", "Albe"))


class ScriptedDev(Device):
    """A phone whose screens change as it is tapped: `script` maps the number of taps made to the screen."""

    def __init__(self, script):
        super().__init__()
        self.script, self.taps, self.clock = script, [], 0.0

    def now(self):
        self.clock += 0.5
        return self.clock

    def pt(self, x, y):
        return x, y

    async def read(self):
        return self.script[min(len(self.taps), len(self.script) - 1)]

    async def tap(self, point):
        self.taps.append(point)

    async def settle(self, **_):
        return None

    async def sleep(self, _):
        return None


def scripted_creator(dev, monkeypatch, menus):
    from phone import screen as screen_module
    log = []

    class Flows:
        device = dev

        def __init__(self):
            self.log = lambda **event: log.append(event)

        async def close_interruption(self, lines):
            found = screen_module.interruption(lines)
            if found and found[1] == "tap":
                await dev.tap(found[2])
                return True
            return False

        async def scroll(self, *_args, **_kw):
            return None

        async def wait_for(self, step, any_of, **_kw):
            lines = await dev.read()
            for wanted in any_of:
                line = next((line for line in lines if line.text.strip() == wanted), None)
                if line:
                    return wanted, line.point, lines
            raise StepFailed(f"{step}: none of {any_of}")

    creator = PageCreator(Flows(), {"name": "XRT Globe", "category": "News & media website"})
    opened = []

    async def open_menu(self):
        opened.append(len(dev.taps))
        return await dev.read()

    monkeypatch.setattr(PageCreator, "open_menu", open_menu)
    return creator, opened, log


def test_a_location_prompt_over_the_menu_is_skipped_and_the_search_goes_on(monkeypatch):
    prompt = screen("Skip", "To use Location Services, allow", "Facebook to access your location", "Continue", top=200)
    menu = screen("Erika Edith", "Create Facebook Page", "Pages", "Help and support", top=260)
    pages = screen("< Pages", "Create", "Invites", "Followed Pages", top=190)
    dev = ScriptedDev([prompt, menu, pages])
    creator, _, _ = scripted_creator(dev, monkeypatch, None)
    assert asyncio.run(creator.open_pages()) == "pages"
    assert dev.taps == [(300.0, 200.0), (300.0, 460.0)]     # Skip, then Pages


def test_a_menu_that_closes_on_see_more_is_reopened_then_create_facebook_page_is_used(monkeypatch):
    menu = screen("Alberta Kathleen", "Create Facebook Page", "Friends (0 online)", "See more", "Help and support", top=260)
    feed = screen("facebook", "What's on your mind?", "Create story", top=190)
    name = screen("Page name", "Next", top=400)
    # See more (tap 1) closes the menu; reopened, See more (tap 2) closes it again; Create Facebook Page (tap 3).
    dev = ScriptedDev([menu, feed, feed, name])

    async def open_menu(self):
        # After a close the menu is opened again: the screen goes back to it until the next tap.
        dev.script[len(dev.taps)] = menu
        return menu

    creator, _, log = scripted_creator(dev, monkeypatch, None)
    monkeypatch.setattr(PageCreator, "open_menu", open_menu)
    assert asyncio.run(creator.open_pages()) == "create"
    assert dev.taps[-1] == (300.0, 360.0)                    # Create Facebook Page
    assert any(event.get("note", "").startswith("closed while searched") for event in log)


def test_an_account_acting_as_a_page_is_skipped_with_the_page_named(monkeypatch):
    menu = [Line("Local Report", (328.0, 261.0)), Line("Your shortcuts", (160.0, 405.0)), Line("Pages", (160.0, 900.0))]
    dev = ScriptedDev([menu, PAGE_MODE_PAGES])
    creator, _, _ = scripted_creator(dev, monkeypatch, None)
    from phone.page_create import ActingAsPage
    with pytest.raises(ActingAsPage) as raised:
        asyncio.run(creator.open_pages())
    assert raised.value.page_name == "Local Report" and "Local Report" in str(raised.value)


def test_a_run_on_an_account_acting_as_a_page_ends_skipped_with_nothing_made(monkeypatch):
    from phone.page_create import ActingAsPage

    async def run(self):
        raise ActingAsPage("Local Report")

    async def nothing(self):
        return None

    monkeypatch.setattr(PageCreator, "run", run)
    monkeypatch.setattr(PageCreator, "leave", nothing)
    from phone import flows
    monkeypatch.setattr(flows.Flows, "open_feed", nothing)
    result = asyncio.run(run_page_create(Device(), {"name": "Lens", "category": "Food"}, lambda **_: None))
    assert result["status"] == "skipped" and result["page"] == "already_page" and result["create_tapped"] is False
    assert result["using_page"] == "Local Report"


def test_a_screen_opening_over_the_feed_is_waited_out_before_the_menu():
    """"Save your login info to Facebook?" can open just after the feed showed; its first frame is blank."""
    blank = [Line("12:26", (40.0, 50.0))]
    feed = [Line("facebook", (400.0, 160.0)), Line("What's on your mind?", (500.0, 300.0))]
    menu = [Line("Your shortcuts", (300.0, 500.0)), Line("Settings and privacy", (300.0, 1500.0))]

    class Device:
        width, height = 1080, 2274

        def __init__(self):
            self.screens, self.taps = [blank, feed, menu, menu], []

        def pt(self, x, y):
            return x, y

        def dimmed(self):
            return False

        def find_icon(self, name):
            return None

        async def read(self):
            return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

        async def tap(self, point):
            self.taps.append(point)

        async def settle(self, **_):
            pass

    class Flows:
        def __init__(self):
            self.device, self.log, self.returns = Device(), lambda **_: None, 0

        async def discard_until_feed(self):
            self.returns += 1

        async def close_interruption(self, lines):
            return False

        async def wait_for(self, step, any_of, **_):
            lines = await self.device.read()
            return any_of[0], None, lines

    flows = Flows()
    assert asyncio.run(PageCreator(flows, {"name": "Lens", "category": "Digital creator"}).open_menu()) == menu
    assert flows.returns == 2 and len(flows.device.taps) == 1


class FakeDevice:
    """1080 px wide (pt is identity); shows `screens` in turn, keeping the last one, and records taps."""
    width, height = 1080, 2274

    def __init__(self, screens, home=None):
        self.screens, self.home, self.taps, self.clock = list(screens), home, [], 0.0

    def pt(self, x, y):
        return x, y

    def now(self):
        self.clock += 1.0
        return self.clock

    def dimmed(self):
        return False

    def find_icon(self, name):
        return self.home

    def snapshot(self, name):
        return None

    async def read(self):
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    async def tap(self, point):
        self.taps.append(point)

    async def settle(self, **_):
        pass


class FakeFlows:
    def __init__(self, device):
        self.device, self.log, self.returns = device, lambda **_: None, 0

    async def discard_until_feed(self):
        self.returns += 1

    async def close_interruption(self, lines):
        return False

    async def wait_for(self, step, any_of, **_):
        lines = await self.device.read()
        return any_of[0], None, lines


PAGE_KIND = [Line("Create", (540.0, 162.0)), Line("Which option is best for you?", (450.0, 316.0)),
             Line("Create a new Page", (400.0, 452.0)),
             Line("Start fresh with a new name, separate", (530.0, 507.0)),
             Line("Use your existing profile", (400.0, 723.0)),
             Line("Next", (540.0, 1872.0)), Line("Compare options", (540.0, 2028.0))]
NAME_PAGE = [Line("Create a Page", (540.0, 162.0)), Line("Page name", (300.0, 500.0)), Line("Next", (540.0, 2100.0))]


def test_a_new_page_is_chosen_over_professional_mode_before_the_name():
    """December 2026: "Which option is best for you?" comes before the name, and its texts hold "name"."""
    dev = FakeDevice([PAGE_KIND, PAGE_KIND, PAGE_KIND, NAME_PAGE])
    creator = PageCreator(FakeFlows(dev), {"name": "Lens", "category": "Digital creator"})
    asyncio.run(creator.continue_from_menu())
    assert dev.taps == [(400.0, 452.0), (540.0, 1872.0)]
    assert (400.0, 723.0) not in dev.taps


def test_an_option_screen_that_will_not_pass_fails_before_anything_is_made():
    dev = FakeDevice([PAGE_KIND])
    creator = PageCreator(FakeFlows(dev), {"name": "Lens", "category": "Digital creator"})
    with pytest.raises(StepFailed, match="new page option"):
        asyncio.run(creator.choose_new_page())
    assert (400.0, 723.0) not in dev.taps and creator.create_tapped is False


def test_the_menu_button_is_the_last_tab_of_a_tab_bar_under_the_logo():
    """The classic layout: logo at the left edge, the tabs (Home ... ☰) in a row right under it."""
    creator = PageCreator(FakeFlows(FakeDevice([[]], home=(92.0, 276.0))), {"name": "Lens", "category": "Food"})
    assert creator.menu_button((210.0, 162.0)) == ((989, 276.0), "top tab")
    creator = PageCreator(FakeFlows(FakeDevice([[]], home=(92.0, 1100.0))), {"name": "Lens", "category": "Food"})
    assert creator.menu_button((210.0, 162.0)) is None


def test_a_menu_read_into_the_logo_line_is_the_top_left_icon():
    from phone.screen import Line
    creator = PageCreator(FakeFlows(FakeDevice([[]], home=(92.0, 1100.0))), {"name": "Lens", "category": "Food"})
    logo = (249.0, 162.0)  # "三 facebook": the ☰ read as 三 into the logo's line
    assert creator.menu_button(logo, [Line("三 facebook", logo)]) == ((69, 162.0), "top")
    assert creator.menu_button((210.0, 162.0), [Line("facebook", (210.0, 162.0))]) is None


def test_a_screen_covering_the_feed_before_its_tabs_are_found_is_waited_out():
    """Facebook's location request can open between reading the feed and finding its tab bar."""
    feed = [Line("facebook", (210.0, 162.0)), Line("What's on your mind?", (420.0, 420.0))]
    menu = [Line("Your shortcuts", (300.0, 500.0)), Line("Settings and privacy", (300.0, 1500.0))]

    class Device(FakeDevice):
        looks = 0

        def find_icon(self, name):  # the first look lands on the location request
            self.looks += 1
            return None if self.looks == 1 else (92.0, 276.0)

    dev = Device([feed, feed, menu, menu])
    flows = FakeFlows(dev)
    assert asyncio.run(PageCreator(flows, {"name": "Lens", "category": "Food"}).open_menu()) == menu
    assert flows.returns == 2 and dev.taps == [(989, 276.0)]


def test_the_creator_option_is_found_only_on_the_page_type_choice():
    from phone.page_create import creator_option
    assert creator_option(PAGE_TYPE).point == (300.0, 1180.0)
    assert creator_option([Line("For personal use", (300.0, 600.0)), Line("For a business", (300.0, 800.0))]).text \
        == "For personal use"
    assert creator_option([Line("Creator", (300.0, 700.0))]) is None
    assert creator_option([Line("Best for content creators, public figures and", (300.0, 500.0)),
                           Line("Business", (300.0, 700.0))]) is None


def test_creator_is_tapped_then_next_on_the_page_type_choice():
    """Facebook ticks Business; the job picks Creator before Next."""
    dev = FakeDevice([PAGE_TYPE, PAGE_TYPE, NAME_PAGE])
    creator = PageCreator(FakeFlows(dev), {"name": "Lens", "category": "Food"})
    assert asyncio.run(creator.choose_creator()) is True
    assert dev.taps == [(300.0, 1180.0), (540.0, 2120.0)]
    assert (300.0, 860.0) not in dev.taps
    assert asyncio.run(creator.choose_creator()) is False and len(dev.taps) == 2


# As Facebook showed it in December 2026.
PAGE_TYPE = [Line("Page type", (170.0, 250.0)), Line("Select the primary use for your Page", (420.0, 310.0)),
             Line("Get customized features as they become available", (520.0, 400.0)),
             Line("Business", (230.0, 860.0)), Line("Best for businesses that sell products or", (480.0, 920.0)),
             Line("Creator", (300.0, 1180.0)), Line("Best for content creators, public figures and", (500.0, 1240.0)),
             Line("Next", (540.0, 2120.0)), Line("You can change this setting every 7 days.", (540.0, 2240.0))]


def test_facebooks_cant_create_toast_is_read_whole_over_two_lines():
    from phone.page_create import denial
    lines = screen("Choose a category", "News & media website", "Search category", "Popular categories",
                   "Can't Create Page: You can't create", "new pages at this time.")
    assert denial(lines) == "Can't Create Page: You can't create new pages at this time."
    assert denial(screen("Choose a category", "Create a Page")) == ""
    assert denial(screen("Something went wrong")) == ""


def test_a_page_facebook_refused_after_create_is_skipped_not_uncertain(monkeypatch):
    from phone.page_create import PageDenied

    async def run(self):
        self.create_tapped = True
        raise PageDenied("Can't Create Page: You can't create new pages at this time.")

    async def nothing(self):
        return None

    monkeypatch.setattr(PageCreator, "run", run)
    monkeypatch.setattr(PageCreator, "leave", nothing)
    from phone import flows
    monkeypatch.setattr(flows.Flows, "open_feed", nothing)
    result = asyncio.run(run_page_create(Device(), {"name": "Lens", "category": "Food"}, lambda **_: None))
    assert result["status"] == "skipped" and result["page"] == "denied" and result["create_tapped"] is True
    assert "new pages at this time" in result["reason"] and "No Page was made" in result["reason"]


def creator_that_reaches_the_switch(monkeypatch, made: bool):
    async def nothing(self, *_):
        return None

    async def pages(self):
        return "pages"

    async def tapped(self):
        self.create_tapped = True

    async def setup(self):
        return made

    async def stalled(self):
        raise StepFailed("open facebook: could not reach the feed; screen shows ['Introducing Feed specifically for']")

    for step in ("start_create", "enter_name", "choose_category", "leave"):
        monkeypatch.setattr(PageCreator, step, nothing)
    monkeypatch.setattr(PageCreator, "press_create", tapped)
    monkeypatch.setattr(PageCreator, "open_pages", pages)
    monkeypatch.setattr(PageCreator, "finish_setup", setup)
    monkeypatch.setattr(PageCreator, "switch_into_page", stalled)
    from phone import flows
    monkeypatch.setattr(flows.Flows, "open_feed", nothing)


def test_a_page_seen_after_create_stays_created_when_the_switch_fails(monkeypatch):
    # Maple Valley Report, December 2026: the new Page's header showed, then the switch stalled on Facebook's intro
    # and the run was reported uncertain.
    creator_that_reaches_the_switch(monkeypatch, made=True)
    result = asyncio.run(run_page_create(Device(), {"name": "Lens", "category": "Food"}, lambda **_: None))
    assert result["status"] == "completed" and result["page"] == "created" and result["switched"] is False
    assert "could not be switched" in result["reason"]


def test_a_page_never_seen_stays_uncertain_when_the_switch_fails(monkeypatch):
    creator_that_reaches_the_switch(monkeypatch, made=False)
    result = asyncio.run(run_page_create(Device(), {"name": "Lens", "category": "Food"}, lambda **_: None))
    assert result["status"] == "uncertain" and result["page"] == "uncertain"


MENU_UNAVAILABLE_SCREEN = [Line("Menu isn't available", (480.0, 545.0)),
                           Line("There may be a technical problem.", (480.0, 607.0)),
                           Line("Refresh to try again.", (480.0, 660.0)), Line("Refresh", (480.0, 790.0)),
                           Line("Cre", (1050.0, 965.0))]


class MatchingFlows(FakeFlows):
    async def wait_for(self, step, any_of, **_):
        lines = await self.device.read()
        found = next(text for text in any_of if match(lines, text))
        return found, match(lines, found), lines


def test_a_menu_that_is_not_available_is_refreshed_until_it_loads():
    # Denna Carol, Delores Annie: Facebook's menu said "Menu isn't available"; reopening it showed the same.
    feed = [Line("facebook", (400.0, 160.0)), Line("What's on your mind?", (500.0, 300.0))]
    menu = [Line("Your shortcuts", (300.0, 500.0)), Line("Settings and privacy", (300.0, 1500.0))]
    dev = FakeDevice([feed, MENU_UNAVAILABLE_SCREEN, MENU_UNAVAILABLE_SCREEN, menu, menu])
    flows = MatchingFlows(dev)
    assert asyncio.run(PageCreator(flows, {"name": "Lens", "category": "Food"}).open_menu()) == menu
    assert dev.taps[1:] == [(480.0, 790.0), (480.0, 790.0)] and flows.returns == 1


def test_a_menu_that_never_loads_fails_once_saying_so():
    feed = [Line("facebook", (400.0, 160.0)), Line("What's on your mind?", (500.0, 300.0))]
    dev = FakeDevice([feed, MENU_UNAVAILABLE_SCREEN])
    flows = MatchingFlows(dev)
    with pytest.raises(StepFailed, match="did not load after 3 refreshes"):
        asyncio.run(PageCreator(flows, {"name": "Lens", "category": "Food"}).open_menu())
    assert len(dev.taps) == 4 and flows.returns == 1
