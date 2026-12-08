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
