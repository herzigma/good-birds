"""Tests that blur is measured on the bird, using the real model on a drawing of a bird."""
import datetime
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from good_birds.bird import detect_birds, find_bird
from good_birds.models import PhotoInfo, ScoredPhoto
from good_birds.scorer import CENTER, pick_best, score_photo

W, H = 1500, 1000


def _scene(*birds, blur=0):
    """Birds of a given (center x, center y, size) in front of a plain sky."""
    img = np.full((H, W, 3), (150, 185, 215), np.uint8)
    for cx, cy, size in birds:
        def at(x, y):
            return int((cx + x * size) * 16), int((cy + y * size) * 16)

        def shape(color, *points):
            cv2.fillPoly(img, [np.array([at(*p) for p in points])], color, cv2.LINE_AA, 4)

        def ellipse(color, center, axes, angle):
            axes = tuple(int(a * size * 16) for a in axes)
            cv2.ellipse(img, at(*center), axes, angle, 0, 360, color, -1, cv2.LINE_AA, 4)

        shape((45, 40, 40), (-0.25, -0.02), (-0.62, 0.2), (-0.58, 0.27), (-0.15, 0.14))  # tail
        ellipse((70, 60, 55), (0, 0), (0.33, 0.17), -20)  # body
        ellipse((45, 40, 40), (-0.08, 0), (0.26, 0.1), -12)  # wing
        ellipse((70, 60, 55), (0.3, -0.2), (0.12, 0.11), 0)  # head
        shape((220, 150, 40), (0.4, -0.24), (0.56, -0.18), (0.4, -0.15))  # beak
        ellipse((250, 250, 250), (0.33, -0.22), (0.025, 0.025), 0)  # eye
        for x in (0.0, 0.08):
            shape((200, 130, 50), (x, 0.13), (x + 0.02, 0.13), (x + 0.02, 0.33), (x, 0.33))  # legs
    return cv2.GaussianBlur(img, (0, 0), blur) if blur else img


def _texture(img, x, y, size=120):
    """Something very sharp that is not a bird."""
    checks = np.indices((size // 10, size // 10)).sum(axis=0) % 2
    img[y:y + size, x:x + size] = np.kron(checks, np.ones((10, 10)))[..., None] * 200
    return img


def _score(img, *focus):
    info = PhotoInfo(Path("a"), datetime.datetime(2023, 1, 1), "00", focus_points=focus)
    return score_photo(info, Image.fromarray(img))


@pytest.mark.parametrize("bird", [(850, 550, 300), (400, 600, 200), (1000, 400, 100)])
def test_bird_is_found(bird):
    x, y, size = bird
    cx, cy, w, h = find_bird(_scene(bird), CENTER)
    assert (cx * W, cy * H) == (pytest.approx(x, abs=size * 0.2), pytest.approx(y, abs=size * 0.2))
    assert w * W == pytest.approx(size * 1.15, rel=0.35)


def test_tiny_bird_is_found_near_the_focus_point():
    img = _scene((1000, 400, 30))
    assert detect_birds(img) == []
    assert find_bird(img, [(1000 / W, 400 / H, 0.05, 0.05)])[0] == pytest.approx(1000 / W, abs=0.01)


def test_no_bird():
    assert find_bird(_scene(), CENTER) is None
    assert find_bird(_texture(_scene(), 700, 450), CENTER) is None


def test_bird_nearest_the_focus_point_counts():
    img = _scene((350, 500, 250), (1100, 500, 250))
    assert find_bird(img, [(0.2, 0.5, 0.05, 0.05)])[0] < 0.5
    assert find_bird(img, [(0.8, 0.5, 0.05, 0.05)])[0] > 0.5


def test_bird_is_measured_even_if_the_camera_focused_elsewhere():
    focus = (0.1, 0.15, 0.05, 0.05)
    for blur in (2, 4):
        score = _score(_texture(_scene((850, 550, 300), blur=blur), 90, 90), focus)
        assert score.on_bird
        assert score.blur == pytest.approx(blur, rel=0.2)


def test_focus_point_is_measured_if_there_is_no_bird():
    score = _score(_texture(_scene(), 700, 450))
    assert not score.on_bird
    assert score.blur < 0.5


def test_photos_with_a_bird_are_preferred():
    def photo(name, blur, on_bird):
        info = PhotoInfo(Path(name), datetime.datetime(2023, 1, 1), "00")
        return ScoredPhoto(info, blur=blur, on_bird=on_bird, scored=True)

    assert pick_best([photo("water", 0.5, False), photo("bird", 1.5, True)]).info.path.name == "bird"
    assert pick_best([photo("a", 0.5, False), photo("b", 1.5, False)]).info.path.name == "a"
    # Nothing measurable on the bird: better the focus point than nothing
    assert pick_best([photo("water", 0.5, False), photo("bird", None, True)]).info.path.name == "water"
