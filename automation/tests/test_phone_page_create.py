"""Create Page on a phone: reading Page names and category suggestions, and never calling a tapped Create failed."""
import asyncio

import pytest

from phone.flows import StepFailed
from phone.page_create import (PageCreator, button_enabled, category_suggestion, create_button_line, menu_target,
                               pick_category, run_page_create, same_name)
from phone.screen import Line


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
