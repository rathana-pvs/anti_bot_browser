"""Facebook's own placeholder pictures on a Page, told apart from real ones by their pixels.

Shared by the phone and the PC versions of Fill Page info: both only add a profile picture or a
cover where the Page still shows Facebook's default.
"""

import cv2
import numpy as np


def default_profile_picture(image: np.ndarray, centre: tuple[float, float], radius: float) -> bool:
    """Facebook's own picture: one letter on a flat coloured circle. Most of the circle is one colour,
    nearly all the rest is the letter's, and that colour is not grey: a picture still loading draws a
    flat grey circle first, and a real photo or logo spreads over many colours."""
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
    top = values[order[0]]
    channels = np.array([top // 10000, top // 100 % 100, top % 100]) * 24
    return int(channels.max() - channels.min()) > 30


def default_cover(image: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """Facebook's own cover: a plain grey gradient, with no colour anywhere."""
    x0, y0, x1, y1 = box
    crop = image[max(0, y0):y1, max(0, x0):x1].astype(np.int16)
    if crop.size == 0:
        return False
    spread = crop.max(axis=2) - crop.min(axis=2)
    return float((spread <= 14).mean()) >= 0.97
