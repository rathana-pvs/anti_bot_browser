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


def test_a_page_without_edit_profile_tries_each_top_bar_pencil_height():
    """New Pages run the cover up under the status bar, so the pencil sits higher: a tap at the old height
    lands on the cover (its sheet is closed) and the next try takes the higher pencil."""
    import asyncio

    from phone.page_info import COVER_SHEET, EDIT_TITLE, PageEditor
    from phone.screen import Line

    class Device:
        width, height = 1080, 2274

        def __init__(self):
            self.taps, self.keys = [], []

        def pt(self, x, y):
            return x, y

        async def read(self):
            return [Line("Amber Ridge Gazette", (540, 920)), Line("0 followers · 0 following", (540, 1051))]

        async def tap(self, point):
            self.taps.append(point)

        async def key(self, code):
            self.keys.append(code)

        async def settle(self, **_):
            return None

    answers = iter([COVER_SHEET[0], EDIT_TITLE])

    class Flows:
        def __init__(self):
            self.device = Device()

        log = staticmethod(lambda **_: None)

        async def discard_until_feed(self):
            return None

        async def open_profile(self):
            return None

        async def profile_to_top(self):
            return None

        async def scroll(self, *_args, **_kw):
            return None

        async def wait_for(self, *_args, **_kw):
            return next(answers), None, []

    flows = Flows()
    asyncio.run(PageEditor(flows).open())
    assert flows.device.taps == [(800, 206), (800, 137)] and len(flows.device.keys) == 1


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
