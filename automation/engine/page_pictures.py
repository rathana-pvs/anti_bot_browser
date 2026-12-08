"""Facebook's own placeholder pictures on a Page, told apart from real ones by their pixels.

Shared by the phone and the PC versions of Fill Page info: both only add a profile picture or a
cover where the Page still shows Facebook's default.
"""

import cv2
import numpy as np


def default_profile_picture(image: np.ndarray, centre: tuple[float, float], radius: float) -> bool:
    """Facebook's own picture: one letter on a flat circle. Most of the circle is one colour and nearly
    all the rest is the letter's; a real photo or logo spreads over many colours. The circle is often
    coloured, sometimes grey with a dark letter; a picture still loading draws a flat grey circle
    with no letter, which is not a default."""
    x, y, r = int(centre[0]), int(centre[1]), int(radius)
    crop = image[max(0, y - r):y + r, max(0, x - r):x + r]
    if crop.size == 0:
        return False
    mask = np.zeros(crop.shape[:2], np.uint8)
    cv2.circle(mask, (crop.shape[1] // 2, crop.shape[0] // 2), int(r * 0.85), 255, -1)
    pixels = (crop[mask > 0] // 24).astype(np.int32)
    if not len(pixels):
        return False
    keys = pixels[:, 0] * 10000 + pixels[:, 1] * 100 + pixels[:, 2]
    values, counts = np.unique(keys, return_counts=True)
    order = np.argsort(counts)[::-1]
    shares = counts[order] / len(keys)
    if shares[0] < 0.55 or shares[:2].sum() < 0.9:
        return False
    def colour(key):
        return np.array([key // 10000, key // 100 % 100, key % 100]) * 24
    main = colour(values[order[0]])
    if int(main.max() - main.min()) > 30:
        return True
    # A grey circle: Facebook's grey default when it carries a clearly darker letter; a picture
    # still loading is flat grey with no letter on it.
    if len(order) < 2 or shares[1] < 0.06:
        return False
    return abs(float(main.mean()) - float(colour(values[order[1]]).mean())) > 40


def default_cover(image: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """Facebook's own cover: a plain grey gradient, with no colour anywhere."""
    x0, y0, x1, y1 = box
    crop = image[max(0, y0):y1, max(0, x0):x1].astype(np.int16)
    if crop.size == 0:
        return False
    spread = crop.max(axis=2) - crop.min(axis=2)
    return float((spread <= 14).mean()) >= 0.97
