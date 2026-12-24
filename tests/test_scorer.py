"""
Tests that the scorer measures what it claims to.

They damage a perfectly sharp picture by a known amount and check that the amount comes
back out, so no opinion about which photo is better is involved.
"""
import datetime
from pathlib import Path

import cv2
import numpy as np
import pytest
from click.testing import CliRunner
from PIL import Image

import good_birds.cli as cli
from good_birds.models import PhotoInfo, ScoredPhoto
from good_birds.scanner import parse_focus_points
from good_birds.scorer import (
    BLUR_TOLERANCE, measure_blur, measure_clipping, pick_best, score_photo, sharp_limit,
)

SIZE = 768


def _scene(low=70, high=180):
    """Sharp shapes with edges in every direction in the middle of a plain background."""
    img = np.full((SIZE, SIZE), low, dtype=np.uint8)
    c = SIZE // 2
    cv2.circle(img, (c, c), 60, high, -1)
    cv2.rectangle(img, (c - 30, c - 30), (c + 30, c + 30), low, -1)
    return img


def _blur(img, sigma):
    return cv2.GaussianBlur(img, (0, 0), sigma)


def _noise(img, sigma=6):
    noisy = img + np.random.default_rng(0).normal(0, sigma, img.shape)
    return np.clip(noisy, 0, 255).astype(np.uint8)


def _shake(img, w, h):
    return cv2.blur(img, (w, h))


# --- Blur ---

def test_sharp_scene_measures_as_sharp():
    assert measure_blur(_scene()) < 0.5


@pytest.mark.parametrize("sigma", [1, 2, 4])
def test_known_blur_is_recovered(sigma):
    assert measure_blur(_blur(_scene(), sigma)) == pytest.approx(sigma, rel=0.15)


@pytest.mark.parametrize("sigma", [1, 2, 4])
def test_known_blur_is_recovered_through_noise(sigma):
    assert measure_blur(_noise(_blur(_scene(), sigma))) == pytest.approx(sigma, rel=0.25)


@pytest.mark.parametrize("damage", [lambda img: img, _noise])
def test_more_blur_always_measures_as_more_blur(damage):
    # Blur wider than the detail itself is underestimated, but must still rank last
    blurs = [measure_blur(damage(_blur(_scene(), sigma))) for sigma in (1, 2, 4, 8, 12)]
    assert blurs == sorted(blurs)


def test_noise_does_not_make_a_photo_sharper():
    slightly_soft = _blur(_scene(), 1.5)
    assert measure_blur(_noise(slightly_soft)) == pytest.approx(measure_blur(slightly_soft), abs=BLUR_TOLERANCE)


def test_noise_in_a_dark_photo_is_not_detail():
    dark = np.zeros((SIZE, SIZE), np.uint8)
    assert measure_blur(_noise(dark)) is None
    # Half the noise is cut off at black, so this is less exact, but it must not look sharp
    assert measure_blur(_noise(_blur(_scene(low=0, high=60), 3))) > 2


def test_very_fine_texture_can_still_be_ranked():
    # Thin lines are sharper than any single edge, so they measure below zero
    lines = np.full((SIZE, SIZE), 70, np.uint8)
    for i in range(SIZE // 2 - 96, SIZE // 2 + 96, 24):
        lines[i, 250:-250] = lines[250:-250, i] = 180
    blurs = [measure_blur(lines), measure_blur(_blur(lines, 0.5)), measure_blur(_blur(lines, 1))]
    assert blurs[0] < 0
    assert blurs == sorted(blurs) and len(set(blurs)) == 3


def test_contrast_and_brightness_do_not_change_blur():
    img = _blur(_scene(), 1.5)
    expected = measure_blur(img)
    assert measure_blur((img * 0.5).astype(np.uint8)) == pytest.approx(expected, abs=0.05)
    assert measure_blur((img * 0.5 + 100).astype(np.uint8)) == pytest.approx(expected, abs=0.05)


@pytest.mark.parametrize("w,h", [(9, 1), (1, 9)])
def test_camera_shake_in_one_direction_is_detected(w, h):
    assert measure_blur(_shake(_scene(), w, h)) > measure_blur(_scene()) + 1


def test_only_the_focus_point_matters():
    # Soft bird in the middle, sharp clutter in the corner
    img = _blur(_scene(), 3)
    img[:200, :200] = np.kron(np.indices((20, 20)).sum(axis=0) % 2, np.ones((10, 10))) * 200
    corner = ((0.13, 0.13, 0.06, 0.06),)
    assert measure_blur(img) == pytest.approx(3, rel=0.15)
    assert measure_blur(img, corner) < 0.5


def test_bird_just_outside_the_focus_point_is_found():
    sky = ((0.28, 0.5, 0.06, 0.06),)
    assert measure_blur(_noise(_blur(_scene(), 2)), sky) == pytest.approx(2, rel=0.15)


@pytest.mark.parametrize("img", [np.full((SIZE, SIZE), 128, np.uint8), _noise(np.full((SIZE, SIZE), 128, np.uint8))])
def test_nothing_to_measure(img):
    assert measure_blur(img) is None


def test_sharp_limit_scales_with_resolution():
    assert sharp_limit(5472, 3648) == pytest.approx(1.1, abs=0.01)
    assert sharp_limit(2736, 1824) == pytest.approx(0.55, abs=0.01)


# --- Clipping ---

def test_clipping_is_measured_at_the_focus_point():
    img = np.full((100, 100), 128, np.uint8)
    img[:20] = 255
    assert measure_clipping(img) == 0
    img[:50] = 255
    assert measure_clipping(img) == pytest.approx(0.5, abs=0.05)


def test_black_birds_are_not_clipped():
    assert measure_clipping(np.zeros((100, 100), np.uint8)) == 0


# --- Picking the best ---

def _scored(name, blur, clipping=0.0):
    info = PhotoInfo(Path(name), datetime.datetime(2023, 1, 1), "00")
    return ScoredPhoto(info, blur=blur, clipping=clipping, scored=blur is not None)


def _best(*photos):
    best = pick_best([_scored(*p) for p in photos])
    return best and best.info.path.name


def test_sharpest_wins_even_if_more_clipped():
    assert _best(("soft", 2.0, 0.0), ("sharp", 1.0, 0.3)) == "sharp"


def test_equally_sharp_photos_are_decided_by_clipping():
    assert _best(("clipped", 1.0, 0.3), ("clean", 1.1, 0.0)) == "clean"
    assert _best(("a", 1.1, 0.001), ("b", 1.0, 0.002)) == "b"


def test_unmeasured_photos_are_never_best():
    assert _best(("none", None), ("soft", 9.0)) == "soft"
    assert _best(("none", None)) is None


# --- Focus points ---

# Three points: center, upper right, lower left on an EOS body
AF = dict(
    is_raw=True, model="Canon EOS 7D Mark II", image_size="1000x500", width="1000", height="500",
    xs="0 200 -200", ys="0 100 -100", widths="40 40 40", heights="50 50 50",
)


def test_focus_points_in_focus_are_used():
    assert parse_focus_points(**AF, in_focus="1,2", selected="0") == (
        pytest.approx((0.7, 0.3, 0.04, 0.1)), pytest.approx((0.3, 0.7, 0.04, 0.1)),
    )


def test_focus_points_fall_back_to_selected():
    assert parse_focus_points(**AF, in_focus="(none)", selected="1") == (pytest.approx((0.7, 0.3, 0.04, 0.1)),)


def test_powershot_y_axis_points_down():
    af = {**AF, "model": "Canon PowerShot G7 X"}
    assert parse_focus_points(**af, in_focus="1", selected="1") == (pytest.approx((0.7, 0.7, 0.04, 0.1)),)


def test_focus_points_ignored_when_unusable():
    assert parse_focus_points(**AF, in_focus="-", selected="-") == ()
    assert parse_focus_points(**AF, in_focus="9", selected="0") == ()
    assert parse_focus_points(**{**AF, "width": "-"}, in_focus="1", selected="1") == ()
    # A crop or resize of the original keeps the tags, but they no longer match
    assert parse_focus_points(**{**AF, "is_raw": False, "image_size": "800x500"}, in_focus="1", selected="1") == ()


def test_score_photo_looks_at_the_focus_points():
    img = _blur(_scene(), 3)
    img[:200, :200] = np.kron(np.indices((20, 20)).sum(axis=0) % 2, np.ones((10, 10))) * 200
    info = PhotoInfo(Path("a"), datetime.datetime(2023, 1, 1), "00")
    assert score_photo(info, Image.fromarray(img)).blur == pytest.approx(3, rel=0.15)
    info.focus_points = ((0.13, 0.13, 0.06, 0.06),)
    assert score_photo(info, Image.fromarray(img)).blur < 0.5


# --- Ratings given ---

@pytest.fixture
def ratings(tmp_path, monkeypatch):
    """Run the CLI on images given as name=(second taken, pixels) and return the ratings it gives."""
    def run(*args, **images):
        for name, (second, pixels) in images.items():
            exif = Image.Exif()
            exif.get_ifd(0x8769)[0x9003] = f"2023:01:01 12:00:{second:02}"  # DateTimeOriginal
            Image.fromarray(pixels).save(tmp_path / f"{name}.jpg", exif=exif, quality=98)
        given = {}
        monkeypatch.setattr(cli, "is_exiftool_installed", lambda: False)
        monkeypatch.setattr("good_birds.scanner.get_exiftool_cmd", lambda: None)
        monkeypatch.setattr(cli, "write_rating", lambda path, rating, **_: given.update({path.stem: rating}) or True)
        result = CliRunner().invoke(cli.main, [str(tmp_path), "--dry-run", *args])
        assert result.exit_code == 0, result.output
        return given
    return run


def test_ratings_depend_on_absolute_sharpness(ratings):
    sharp, soft, softer = _scene(), _blur(_scene(), 3), _blur(_scene(), 5)
    images = dict(a=(1, sharp), b=(1, soft), c=(10, soft), d=(10, softer), e=(20, soft))
    # The best of a soft burst, or a soft photo on its own, does not get 5 stars
    assert ratings("--max-blur", "1", **images) == dict(a=5, b=1, c=3, d=1, e=3)


def test_photo_with_nothing_to_measure_is_not_rated(ratings):
    assert ratings("--max-blur", "1", a=(1, _scene()), empty=(1, np.full((SIZE, SIZE), 128, np.uint8))) == dict(a=5)
