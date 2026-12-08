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


def test_overwrite_reads_a_filled_row_and_compares_it_with_the_plan():
    from tasks.facebook_page_info import editor_value, heading_of, row_value, same_value
    contact = [line("Phone", 868, 235, 60), line("+1 212-555-0184", 952, 279, 120), line("Mobile", 912, 298, 40),
               line("Email", 865, 342, 50), line("paragon@globdot.com", 970, 386, 150), line("Email", 909, 405, 30)]
    head = heading_of(contact, "Email", 806)
    assert row_value(contact, head, 806, "email")["text"] == "paragon@globdot.com"
    assert same_value("email", "Paragon@GlobDot.com", "paragon@globdot.com")
    assert not same_value("email", "paragon@globdot.com", "news@globdot.com")
    phone = heading_of(contact, "Phone", 806)
    assert row_value(contact, phone, 806, "phone")["text"] == "+1 212-555-0184"
    assert same_value("phone", "+1 212-555-0184", "+1 212-555-0184")
    assert not same_value("phone", "+1 212-555-0184", "+1 916-555-0176")
    editor = contact + [line("US +1", 880, 300, 50), line("212-555-0184", 1000, 300, 110)]
    assert editor_value(editor, phone, "+1 212-555-0184", "phone")["center"] == (1000, 300)


def test_the_intro_bio_is_read_under_its_audience_and_label():
    from tasks.facebook_page_info import heading_of, row_value, same_value
    head = line("Bio", 856, 935, 30)
    intro = [head, line("Public", 893, 979, 60), line("Edit bio", 870, 1014, 60),
             line("Your daily source for breaking news and top", 1000, 1057, 300)]
    shown = row_value(intro, heading_of(intro, "Bio", 806), 806, "bio")["text"]
    assert shown.startswith("Your daily source")
    assert same_value("bio", shown, "Your daily source for breaking news and top stories across the US.")
    assert not same_value("bio", shown, "Get the latest updates on politics.")


def test_a_filled_bio_box_is_not_an_empty_editor_and_its_old_text_is_found():
    from tasks.facebook_page_info import editor_value, open_editor, row_value
    head = line("Bio", 854, 148, 40)
    box = [head, line("Public", 883, 192, 80), line("Edit bio", 869, 228, 68),
           {"text": "Introduce yourself", "center": (906, 270), "bounds": (855, 258, 958, 283)},
           {"text": "Your daily source for breaking national news and top stories from across the United States. Follow us to stay",
            "center": (1241, 292), "bounds": (856, 282, 1627, 303)},
           {"text": "informed on what matters most.", "center": (971, 312), "bounds": (856, 301, 1086, 324)},
           line("Cancel", 1589, 397, 58), line("Save", 1663, 398, 40)]
    assert open_editor(box, head, "Introduce yourself", 806) is None
    assert row_value(box, head, 806, "bio")["text"].startswith("Your daily source")
    old = "Your daily source for breaking national news and top stories from across the United States. Follow us to stay informed on what matters most."
    assert editor_value(box, head, old, "bio")["center"] == (1241, 292)


def test_a_misread_bio_still_counts_as_the_same_and_its_box_is_found_by_its_label():
    from tasks.facebook_page_info import editor_value, same_value
    old = "Your daily source for breaking national news and top stories from across the United States."
    assert same_value("bio", "Yr daiy surc or breakng natnal news and to stores fromacros", old)
    assert not same_value("bio", "Yr daiy surc or breakng natnal news and to stores fromacros",
                          "Trusted news from across the United States, updated throughout the day.")
    head = line("Bio", 854, 148, 40)
    box = [head, {"text": "Introduce yourself", "center": (906, 270), "bounds": (855, 258, 958, 283)},
           {"text": "Your daily source for breaking national news", "center": (1100, 292), "bounds": (856, 282, 1344, 303)}]
    assert editor_value(box, head, "Yr daiy surc or breakng", "bio")["center"] == (1100, 292)
