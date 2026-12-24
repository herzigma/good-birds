"""
Objective scoring: how many pixels of blur are there on the bird?

Blur is measured, not judged. A sharp edge that has been blurred by a Gaussian of
width b looks the same as an ideal edge smoothed by b, so smoothing the photo by two
further known amounts and comparing the edge energy that survives each one gives b:

    energy(s1) / energy(s2) = sqrt((b^2 + s2^2) / (b^2 + s1^2))

Being a ratio, this does not depend on the brightness or contrast of the subject. The
energy that comes from noise is estimated from the flattest parts of the photo and
subtracted first, so a noisy frame does not look sharper than a clean one.

Texture finer than a single edge, such as feather barbs, keeps more energy than the formula
allows for, which makes b^2 negative. That is reported as a negative blur (never below
-FINE), so that very sharp photos can still be told apart.
"""
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image

from .bird import find_bird
from .models import PhotoInfo, ScoredPhoto

# Known smoothing applied to compare edge energy, in pixels
FINE, COARSE = 1.0, 2.0
# Edges must have this many times more energy than the noise to be measured
MIN_SIGNAL_TO_NOISE = 10.0
# Edge directions much weaker than the strongest one say nothing about blur
MIN_DIRECTION_ENERGY = 0.1
# Wider blur than this, in pixels, barely changes the ratio, so measure it on a smaller copy
MAX_RELIABLE = 4.0
# Highest value reported at any one scale
MAX_MEASURABLE = 10.0
# Smallest noise energy assumed, so that a noiseless image does not divide by zero
NOISE_FLOOR = 1e-3
# How far to look on each side of a focus point, in focus point sizes. The point that locked
# on is often on the edge of the bird. If there is only plain sky there, look further out.
NEAR, FAR = 1.5, 6.0
# A bird is measured from edge to edge of its box, and no further
WHOLE_BIRD = 0.5
# Blur differences this small, in pixels, are measurement error
BLUR_TOLERANCE = 0.2

# (center x, center y, width, height) as fractions of the frame
FocusPoint = Tuple[float, float, float, float]
# Used when the camera did not record where it focused
CENTER: Tuple[FocusPoint, ...] = ((0.5, 0.5, 0.08, 0.08),)

_TILE = 64
_MARGIN = 8


@dataclass
class Score:
    blur: Optional[float]  # pixels, lower is sharper (can be negative); None if there is nothing to measure
    clipping: float  # fraction of the measured area that is blown out
    on_bird: bool = False  # False if no bird was found, so the focus point was measured instead


def _edge_energy(gray: np.ndarray) -> np.ndarray:
    """Squared gradients after FINE and COARSE smoothing, in four directions: [2, 4, h, w]."""
    out = []
    for smoothing in (FINE, COARSE):
        smooth = cv2.GaussianBlur(gray, (0, 0), smoothing)
        dx = cv2.Sobel(smooth, cv2.CV_32F, 1, 0, ksize=1)
        dy = cv2.Sobel(smooth, cv2.CV_32F, 0, 1, ksize=1)
        out.append([dx * dx, dy * dy, (dx + dy) ** 2 / 2, (dx - dy) ** 2 / 2])
    return np.array(out)


def _noise_energy(gray: np.ndarray) -> np.ndarray:
    """Edge energy that noise alone produces, taken from the flattest tiles: [2, 4]."""
    h, w = gray.shape
    size = _TILE + 2 * _MARGIN
    if h < size or w < size:
        return np.full((2, 4), NOISE_FLOOR)

    ys = np.linspace(0, h - size, min(16, h // size)).astype(int)
    xs = np.linspace(0, w - size, min(24, w // size)).astype(int)
    tiles, clipped_tiles = [], []
    for y in ys:
        for x in xs:
            tile = gray[y:y + size, x:x + size]
            energy = _edge_energy(tile)[:, :, _MARGIN:-_MARGIN, _MARGIN:-_MARGIN].mean(axis=(2, 3))
            # Clipping hides noise, so only rely on clipped tiles if there is nothing else
            clipped = np.mean((tile <= 1) | (tile >= 254)) > 0.01
            (clipped_tiles if clipped else tiles).append(energy)
    return np.maximum(np.percentile(tiles or clipped_tiles, 2, axis=0), NOISE_FLOOR)


def _focus_mask(shape: Tuple[int, int], points: Sequence[FocusPoint], reach: float = NEAR) -> np.ndarray:
    """Pixels within reach of the focus points, or of the bird."""
    h, w = shape
    mask = np.zeros(shape, dtype=bool)
    for cx, cy, pw, ph in points:
        x0, x1 = (cx - reach * pw) * w, (cx + reach * pw) * w
        y0, y1 = (cy - reach * ph) * h, (cy + reach * ph) * h
        mask[max(int(y0), 0):max(int(y1), 0), max(int(x0), 0):max(int(x1), 0)] = True
    return mask


def _blur_at_scale(gray: np.ndarray, mask: np.ndarray) -> Optional[float]:
    rows, cols = np.where(mask.any(axis=1))[0], np.where(mask.any(axis=0))[0]
    if not len(rows):
        return None
    y0, y1 = max(rows[0] - _MARGIN, 0), rows[-1] + 1 + _MARGIN
    x0, x1 = max(cols[0] - _MARGIN, 0), cols[-1] + 1 + _MARGIN

    noise = _noise_energy(gray)
    energy = _edge_energy(gray[y0:y1, x0:x1])[:, :, mask[y0:y1, x0:x1]].mean(axis=2)
    fine, coarse = np.maximum(energy - noise, 0)
    if coarse[:2].sum() < MIN_SIGNAL_TO_NOISE * noise[1][:2].sum():
        return None

    # Camera shake blurs one direction only, so the blurriest direction counts
    blurs = []
    for f, c, n in zip(fine, coarse, noise[1]):
        if c < MIN_DIRECTION_ENERGY * coarse.max() or c < n:
            continue
        ratio2 = max((f / c) ** 2, 1.0 + 1e-6)
        blur2 = (COARSE ** 2 - ratio2 * FINE ** 2) / (ratio2 - 1)
        blurs.append(min(float(np.copysign(np.sqrt(abs(blur2)), blur2)), MAX_MEASURABLE))
    return max(blurs)


def measure_blur(
    gray: np.ndarray, points: Sequence[FocusPoint] = CENTER, reaches: Sequence[float] = (NEAR, FAR)
) -> Optional[float]:
    """
    Blur at the focus points, as the width (sigma) in pixels of the equivalent Gaussian.
    Slightly negative for texture finer than an edge. Returns None if there is no detail
    there to measure.

    Strong blur leaves fine detail that is weaker than the noise, or too similar at both
    smoothings to tell apart. Shrinking the photo averages the noise away and shrinks the
    blur, so measure strong blur at half and quarter size instead.
    """
    gray = gray.astype(np.float32)
    for reach in reaches:
        result = None
        for scale in (1, 2, 4):
            small = gray
            if scale > 1:
                small = cv2.resize(gray, None, fx=1 / scale, fy=1 / scale, interpolation=cv2.INTER_AREA)
            blur = _blur_at_scale(small, _focus_mask(small.shape, points, reach))
            if blur is not None:
                result = blur * scale
                if blur <= MAX_RELIABLE:
                    break
        if result is not None:
            return result
    return None


def measure_clipping(gray: np.ndarray, points: Sequence[FocusPoint] = CENTER, reach: float = NEAR) -> float:
    """
    Fraction of the measured area that is blown out. Pure black is not counted, because
    a black bird is meant to be black.
    """
    area = gray[_focus_mask(gray.shape, points, reach)]
    return float(np.mean(area >= 251)) if area.size else 0.0


def sharp_limit(width: int, height: int) -> float:
    """
    Most blur, in pixels, that still looks sharp when the whole photo is viewed.

    This is the circle of confusion that depth of field tables use, 1/1500 of the
    diagonal. A disc of diameter c spreads light as much as a Gaussian of width c/4.
    """
    return float(np.hypot(width, height) / 1500 / 4)


def score_photo(info: PhotoInfo, img: Image.Image) -> Score:
    gray = np.array(img.convert("L"))
    points = info.focus_points or CENTER
    bird = find_bird(np.array(img.convert("RGB")), points)
    if bird is not None:
        return Score(measure_blur(gray, [bird], [WHOLE_BIRD]), measure_clipping(gray, [bird], WHOLE_BIRD), True)
    return Score(measure_blur(gray, points), measure_clipping(gray, points))


def pick_best(photos: List[ScoredPhoto]) -> Optional[ScoredPhoto]:
    """
    The sharpest photo. Among photos that are equally sharp to within measurement
    error, the one with the least clipping (to the nearest percent) wins.

    Photos in which the bird was found come first, because a sharp focus point elsewhere
    says nothing about how sharp the bird is.
    """
    measured = [p for p in photos if p.blur is not None]
    measured = [p for p in measured if p.on_bird] or measured
    if not measured:
        return None
    sharpest = min(p.blur for p in measured)
    ties = [p for p in measured if p.blur <= sharpest + BLUR_TOLERANCE]
    return min(ties, key=lambda p: (round(p.clipping, 2), p.blur))
