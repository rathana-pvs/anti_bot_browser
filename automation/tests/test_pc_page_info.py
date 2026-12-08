"""Fill Page info in a browser: section addresses and reading the About tab's rows."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tasks.facebook_page_info import empty_row, has_link, heading_of, national_number, section_url  # noqa: E402


def line(text, x, y, width=100):
    return {"text": text, "center": (x, y), "bounds": (x - width / 2, y - 12, x + width / 2, y + 12)}


def test_section_addresses():
    assert section_url("https://www.facebook.com/profile.php?id=615967&sk=about", "directory_contact_info") == \
        "https://www.facebook.com/profile.php?id=615967&sk=directory_contact_info"
    assert section_url("https://www.facebook.com/perfecttiming", "about") == \
        "https://www.facebook.com/perfecttiming?sk=about"


# The Contact info panel as OCR read it, the left menu included. The envelope icon was read into the
# Email row's text, so that row starts where its heading does; only its centre sits further right.
CONTACT = [
    line("Links", 573, 728), line("Contact info", 599, 875),
    line("Phone", 866, 593, 70), line("Phone number", 941, 639, 112),
    line("Email", 864, 677, 61), line("Email", 890, 724, 105),
    line("Messenger", 886, 765), line("Perfect Timing", 942, 810),
]


def test_an_empty_row_is_the_grey_label_under_its_heading():
    assert empty_row(CONTACT, "Phone", "Phone number", 806)["center"] == (941, 639)
    assert empty_row(CONTACT, "Email", "Email", 806)["center"] == (890, 724)
    filled = [item for item in CONTACT if item["center"] != (890, 724)] + [line("news@asiandot.com", 960, 724)]
    assert empty_row(filled, "Email", "Email", 806) is None
    # Facebook draws a saved email over a small "Email" caption, which is not an empty row.
    captioned = [item for item in CONTACT if item["center"] != (890, 724)] + [
        line("ridetimes@asiandot.com", 960, 715, 190), line("Email", 890, 740, 40)]
    assert empty_row(captioned, "Email", "Email", 806) is None


def test_the_left_menu_is_not_a_heading():
    menu_only = [line("Links", 573, 728)]
    assert heading_of(menu_only, "Links", 806) is None
    panel = menu_only + [line("Links", 864, 471, 50), line("Add up to 10 links.", 902, 496), line("asiandot.com", 939, 550)]
    head = heading_of(panel, "Links", 806)
    assert head["center"] == (864, 471) and has_link(panel, head)
    assert not has_link(panel[:3], head)


def test_the_phone_editor_gets_the_number_without_its_country_code():
    assert national_number("+1 303-555-0123") == "303-555-0123"
    assert national_number("+1 (212) 555-0126") == "212-555-0126"
    assert national_number("+44 20 7946 0000") == "+44 20 7946 0000"


def test_the_about_menu_item_is_found_only_in_the_about_menu():
    from tasks.facebook_page_info import about_tab, menu_item
    menu = [line("About", 545, 200, 60), line("Intro", 540, 245, 40), line("Category", 553, 270),
            line("Personal details", 575, 295), line("Details", 545, 320), line("Links", 541, 345)]
    assert menu_item(menu, "Links", 806)["center"] == (541, 345)
    assert menu_item(menu, "Details", 806)["center"] == (545, 320)
    # The profile page: an "About" tab above "Details" and "Links" cards, with no Intro under it.
    profile = [line("All", 565, 862, 20), line("About", 628, 862, 44), line("Reels", 702, 862, 40),
               line("Details", 588, 1000, 60), line("Links", 581, 1100, 50)]
    assert menu_item(profile, "Links", 806) is None
    assert about_tab(profile, 806)["center"] == (628, 862)
    assert about_tab(menu, 806) is None


def test_a_menu_item_below_the_fold_is_found_in_the_menu_column():
    from tasks.facebook_page_info import menu_column_item
    scrolled = [line("Contact info", 40, 300, 90), line("Travel", 577, 400, 45), line("Contact info", 590, 450, 90)]
    assert menu_column_item(scrolled, "Contact info", 806)["center"] == (590, 450)


def test_only_the_cover_band_button_means_no_cover():
    from tasks.facebook_page_info import cover_button
    name = line("Ridge Times", 838, 677, 190)
    card = line("Add cover photo", 661, 1066, 125)  # "Finish setting up your Page" in the feed
    band = line("Add cover photo", 1653, 571, 120)
    assert cover_button([name, band, card], name)["center"] == (1653, 571)
    assert cover_button([name, card], name) is None


def test_an_intro_bio_editor_already_open_is_used():
    from tasks.facebook_page_info import open_editor
    head = line("Bio", 856, 935, 30)
    items = [head, line("Public", 893, 979, 60), line("Edit bio", 870, 1014, 60), line("Introduce yourself", 907, 1057, 100)]
    assert open_editor(items, head, "Introduce yourself", 806)["center"] == (907, 1057)
    filled = items[:3] + [line("Your daily source for news.", 960, 1057, 200)]
    assert open_editor(filled, head, "Introduce yourself", 806) is None


def _circle(fill, letter=None, noise=False):
    import cv2
    import numpy as np
    image = np.full((240, 240, 3), 255, np.uint8)
    cv2.circle(image, (120, 120), 100, fill, -1)
    if letter is not None:
        cv2.putText(image, "O", (62, 160), cv2.FONT_HERSHEY_SIMPLEX, 4, letter, 22)
    if noise:
        image = np.random.default_rng(1).integers(0, 255, image.shape, dtype=np.uint8)
    return image


def test_default_pictures_grey_or_coloured_but_not_a_loading_circle():
    from engine.page_pictures import default_profile_picture
    assert default_profile_picture(_circle((120, 120, 120), (48, 48, 30)), (120, 120), 90)   # grey "O"
    assert default_profile_picture(_circle((210, 150, 210)), (120, 120), 90)                  # coloured
    assert not default_profile_picture(_circle((230, 230, 230)), (120, 120), 90)              # loading
    assert not default_profile_picture(_circle((0, 0, 0), noise=True), (120, 120), 90)        # a photo
