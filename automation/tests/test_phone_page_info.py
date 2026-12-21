"""Fill Page info on a phone: finding Edit Page's pictures in a screenshot, whatever the Page's layout."""
import cv2
import numpy as np
import pytest

from phone.page_info import default_cover, default_profile_picture, find_pictures

W, H = 576, 1280
TOP, INTRO = 160, 563


def edit_page(centre, radius, cover_button, *, white_badge):
    """A grey cover, the letter-avatar circle with its badge, the cover's camera button, and the white
    card below the cover with rounded corners (which also read as circles)."""
    image = np.full((H, W, 3), 255, np.uint8)
    for y in range(130, 500):
        image[y, :] = 150 + (y - 130) * 60 // 370
    cv2.rectangle(image, (0, 480), (W, H), (255, 255, 255), -1)
    cv2.circle(image, (20, 500), 20, (255, 255, 255), -1)
    cv2.circle(image, (W - 20, 500), 20, (255, 255, 255), -1)
    cv2.circle(image, centre, radius + 6, (255, 255, 255), -1)
    cv2.circle(image, centre, radius, (140, 220, 250), -1)
    cv2.putText(image, "L", (centre[0] - radius // 3, centre[1] + radius // 3), cv2.FONT_HERSHEY_SIMPLEX,
                radius / 30, (40, 110, 180), radius // 6)
    badge = (int(centre[0] + radius * 0.7), int(centre[1] + radius * 0.7))
    cv2.circle(image, badge, 24, (230, 230, 230), -1)
    cv2.circle(image, badge, 24, (200, 200, 200), 2)
    cv2.circle(image, cover_button, 24, (255, 255, 255) if white_badge else (90, 90, 90), -1)
    cv2.circle(image, cover_button, 24, (60, 60, 60), 2)
    return image, badge


@pytest.mark.parametrize("centre, radius, cover_button, white", [
    ((288, 444), 115, (530, 442), True),   # a large centred picture (a Page with a bio)
    ((101, 384), 62, (514, 302), False),   # a small picture on the left
])
def test_the_pictures_are_found_in_either_layout(centre, radius, cover_button, white):
    image, badge = edit_page(centre, radius, cover_button, white_badge=white)
    found = find_pictures(image, TOP, INTRO)
    assert found is not None
    assert np.hypot(found.centre[0] - centre[0], found.centre[1] - centre[1]) < 8
    assert np.hypot(found.profile_badge[0] - badge[0], found.profile_badge[1] - badge[1]) < 12
    assert found.cover_badge and np.hypot(found.cover_badge[0] - cover_button[0],
                                          found.cover_badge[1] - cover_button[1]) < 8
    assert default_profile_picture(image, found.centre, found.radius * 0.9)
    assert default_cover(image, found.cover_box)
    photo = image.copy()
    x0, y0, x1, y1 = found.cover_box
    photo[y0:y1, x0:x1] = np.random.default_rng(1).integers(0, 255, (y1 - y0, x1 - x0, 3))
    assert not default_cover(photo, found.cover_box)


def test_no_picture_is_none():
    assert find_pictures(np.full((H, W, 3), 255, np.uint8), TOP, INTRO) is None


def test_the_city_result_allows_a_shorter_or_longer_name_in_the_same_state():
    from phone.page_info import city_result
    from phone.screen import Line

    def lines(*texts):
        return [Line(text, (100, 400 + 60 * index)) for index, text in enumerate(texts)]

    results = lines("New York, New York", "United States", "New City, New York", "New York Mills, Minnesota")
    assert city_result(results, "New York City", "New York").text == "New York, New York"
    results = lines("Trenton, Michigan", "Trenton, Georgia", "Trenton, New Jersey")
    assert city_result(results, "Trenton", "New Jersey").text == "Trenton, New Jersey"
    results = lines("Springfield Gardens, New York", "Springfield, Illinois")
    assert city_result(results, "Springfield", "Illinois").text == "Springfield, Illinois"
    assert city_result(lines("Chicago, Illinois"), "Evansville", "Indiana") is None


class _ProfileDevice:
    width, height = 1080, 2274

    def __init__(self, image, point, initial="profile", after_tap="edit"):
        from phone.screen import load_templates

        self.templates = load_templates()
        self.frame, self.point = image, point
        self.screen, self.initial, self.after_tap = initial, initial, after_tap
        self.taps, self.keys, self.snapshots = [], [], []
        self.time = 0.0

    def pt(self, x, y):
        return x, y

    async def read(self):
        from phone.screen import Line

        if self.screen == "feed":
            return [Line("≡ facebook", (155, 180)), Line("What's on your min", (300, 415)),
                    Line("Post", (740, 315)), Line("0 followers", (300, 1200))]
        if self.screen == "edit":
            return [Line("Edit Page", (540, 199))]
        if self.screen == "personal editor":
            return [Line("Edit profile", (540, 199)), Line("Friends", (300, 1500))]
        if self.screen == "personal profile":
            return [Line("300 friends", (540, 1060)), Line("Edit profile", self.point)]
        lines = [Line("Page Example", (540, 960)), Line("0 followers · 0 following", (540, 1051)),
                 Line("Advertise", (735, 1340))]
        if self.screen == "profile with label":
            lines.append(Line("Edit profile", self.point))
        return lines

    def judged_image(self):
        return self.frame

    async def tap(self, point):
        self.taps.append(point)
        assert point == pytest.approx(self.point, abs=1)
        self.screen = self.after_tap

    async def key(self, code):
        self.keys.append(code)

    async def settle(self, **_):
        pass

    def now(self):
        return self.time

    async def sleep(self, duration):
        self.time += duration

    def snapshot(self, name):
        self.snapshots.append(name)


def _profile_flows(device, opened=None):
    from phone.flows import Flows

    class ProfileFlows(Flows):
        opens = 0

        async def discard_until_feed(self):
            self.device.screen = "feed"

        async def open_profile(self, *, select_posts=True):
            assert not select_posts
            self.opens += 1
            self.device.screen = next(opened) if opened is not None else self.device.initial

        async def scroll(self, *_args):
            pass

    return ProfileFlows(device, lambda **_: None)


@pytest.mark.parametrize("template, point", [
    ("page_edit_toolbar", (800, 137)),
    ("page_edit_toolbar", (840, 206)),
    ("page_edit_toolbar", (800, 325)),
    ("page_edit_cover", (992, 206)),
    ("page_edit_action", (1015, 1340)),
])
def test_edit_control_is_tapped_where_it_is_drawn(template, point):
    import asyncio

    from phone.page_info import PageEditor

    device = _ProfileDevice(np.full((2274, 1080, 3), 255, np.uint8), point)
    pencil = device.templates[template]
    h, w = pencil.shape[:2]
    x, y = point[0] - w // 2, point[1] - h // 2
    device.frame[y:y + h, x:x + w] = pencil
    asyncio.run(PageEditor(_profile_flows(device)).open())
    assert len(device.taps) == 1 and device.keys == []


@pytest.mark.parametrize("edit_option", ["Edit Page", "Edit profile", None])
@pytest.mark.parametrize("template, menu, inverted", [
    ("page_edit_options", (985, 1340), False),
    ("page_toolbar_options", (1010, 186), False),
    ("page_toolbar_options", (1010, 186), True),
])
def test_page_options_can_open_the_page_editor(template, menu, inverted, edit_option):
    import asyncio

    from phone.flows import StepFailed
    from phone.page_info import PageEditor
    from phone.screen import Line

    edit = (300, 500)

    class OptionsDevice(_ProfileDevice):
        async def read(self):
            if self.screen == "options":
                return [Line("Page settings", (540, 195)), Line("Activity log", (300, 600)),
                        Line(edit_option or "Copy Page link", edit)]
            if self.screen == "edit":
                return [Line("Edit Page", (540, 195)), Line("Intro", (95, 1050))]
            return await super().read()

        async def tap(self, point):
            self.taps.append(point)
            if self.screen == "profile":
                assert point == pytest.approx(menu, abs=1)
                self.screen = "options"
            else:
                assert point == edit and edit_option
                self.screen = "edit"

    device = OptionsDevice(np.full((2274, 1080, 3), 255, np.uint8), menu)
    image = device.templates[template]
    if inverted:
        image = cv2.bitwise_not(image)
    h, w = image.shape[:2]
    x, y = menu[0] - w // 2, menu[1] - h // 2
    device.frame[y:y + h, x:x + w] = image
    editor = PageEditor(_profile_flows(device))
    if edit_option:
        asyncio.run(editor.open())
        assert device.taps[1:] == [edit]
    else:
        with pytest.raises(StepFailed, match="Page options"):
            asyncio.run(editor.open())
        assert len(device.taps) == 1 and device.snapshots


def test_landing_on_the_feed_reopens_the_profile_without_tapping_the_feed():
    import asyncio

    from phone.page_info import PageEditor

    device = _ProfileDevice(None, (700, 1340))
    flows = _profile_flows(device, iter(["feed", "profile with label"]))
    asyncio.run(PageEditor(flows).open())
    assert flows.opens == 2
    assert device.taps == [(700, 1340)] and device.keys == []


def test_missing_pencil_fails_without_tapping_a_guessed_position():
    import asyncio

    from phone.flows import StepFailed
    from phone.page_info import PageEditor

    device = _ProfileDevice(None, None)
    with pytest.raises(StepFailed, match="edit control missing from the Page header"):
        asyncio.run(PageEditor(_profile_flows(device)).open())
    assert device.taps == [] and device.keys == []
    assert len(device.snapshots) == 1


def test_personal_profile_editor_is_reported():
    import asyncio

    from phone.flows import StepFailed
    from phone.page_info import PageEditor

    device = _ProfileDevice(None, (700, 1340), initial="personal profile", after_tap="personal editor")
    with pytest.raises(StepFailed, match="personal profile"):
        asyncio.run(PageEditor(_profile_flows(device)).open())
    assert device.taps == [(700, 1340)] and device.keys == []


def test_with_no_result_naming_the_city_the_top_result_is_taken():
    from phone.page_info import city_result, first_result
    from phone.screen import Line
    results = [Line("Washington Mall, Washington D.C.", (300, 800)), Line("United States", (300, 640)),
               Line("Washington D.C., Washington D.C.", (300, 600)), Line("Added by 212.9K others", (300, 680))]
    assert city_result(results, "Washington", "District of Columbia") is None
    assert first_result(results).text == "Washington D.C., Washington D.C."
    assert first_result([Line("United States", (300, 640))]) is None


class _ScrollingPage:
    """Edit Page as a tall list behind a 2274-px screen: its title bar always on top, rows moved by swipes."""

    def __init__(self, rows, offset=0):
        self.rows, self.offset, self.swipes = rows, offset, []
        self.end = max(y for _, y in rows) - 1800
        self.width, self.height = 1080, 2274

    def pt(self, x, y):
        return x, y

    async def read(self):
        from phone.page_info import EDIT_TITLE
        from phone.screen import Line
        shown = [Line(text, (300.0, y - self.offset)) for text, y in self.rows if 200 < y - self.offset < 2200]
        return [Line(EDIT_TITLE, (540.0, 160.0))] + shown

    async def settle(self, **_):
        return None


def _editor(page):
    from phone.page_info import PageEditor

    class Flows:
        device = page
        log = staticmethod(lambda **_: None)

        async def scroll(self, start, end, duration=0.0):
            page.swipes.append("up" if end[1] > start[1] else "down")
            page.offset = min(max(page.offset - (end[1] - start[1]), 0), page.end)

    return PageEditor(Flows())


ROWS = [("Intro", 1100), ("About you", 1300)] + [(f"Row {i}", 1500 + 150 * i) for i in range(30)] + \
       [("Email", 3200), ("Phone number", 3700), ("Address", 4300)]


def test_the_next_field_is_found_below_without_going_back_to_the_top():
    import asyncio
    page = _ScrollingPage(ROWS, offset=1500)          # left mid-page by the last save, Email in view
    label, _ = asyncio.run(_editor(page).find_row("Phone number"))
    assert label.text == "Phone number" and "up" not in page.swipes


def test_a_field_above_is_found_from_the_top_after_the_end():
    import asyncio
    page = _ScrollingPage(ROWS, offset=2500)          # at the end of Edit Page
    label, _ = asyncio.run(_editor(page).find_row("About you"))
    assert label.text == "About you" and "up" in page.swipes


def test_a_label_missing_from_a_search_begun_at_the_top_is_not_searched_again():
    import asyncio
    page = _ScrollingPage(ROWS, offset=0)
    assert asyncio.run(_editor(page).find_row("Websites, blogs, portfolios")) is None
    assert "up" not in page.swipes
