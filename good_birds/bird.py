"""
Finds the bird, so that blur is measured on it and not on whatever the camera focused on.

Uses YOLOX-Tiny (Apache 2.0, see yolox_LICENSE.txt), run by OpenCV. The model only decides
where to measure. It has no say in how sharp the photo is.
"""
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

MODEL = Path(__file__).parent / "yolox_tiny.onnx"
# The model takes a square of this many pixels, and calls birds number 14 of its 80 classes
_INPUT = 416
_BIRD = 14
# Least confidence to believe a detection. Below this, branches start to look like birds.
MIN_CONFIDENCE = 0.4
# Boxes that overlap more than this are the same bird
_SAME_BIRD = 0.5

# left, top, right, bottom in pixels, and confidence
Box = Tuple[float, float, float, float, float]

_net = None


def _grid() -> np.ndarray:
    """Position and size of the cell that each of the model's predictions is relative to."""
    cells = []
    for stride in (8, 16, 32):
        n = _INPUT // stride
        x, y = np.meshgrid(np.arange(n), np.arange(n))
        cells.append(np.stack([x, y, np.full((n, n), stride)], axis=-1).reshape(-1, 3))
    return np.concatenate(cells).astype(np.float32)


_GRID = _grid()


def detect_birds(rgb: np.ndarray, left: int = 0, top: int = 0, size: Optional[int] = None) -> List[Box]:
    """Birds in the photo, or in a square part of it."""
    global _net
    if _net is None:
        # Not cv2.dnn.readNet(path), which can't open paths with non-ASCII characters on Windows
        _net = cv2.dnn.readNetFromONNX(np.frombuffer(MODEL.read_bytes(), dtype=np.uint8))

    part = rgb if size is None else rgb[top:top + size, left:left + size]
    h, w = part.shape[:2]
    scale = _INPUT / max(h, w)
    small = cv2.resize(
        part, (max(round(w * scale), 1), max(round(h * scale), 1)),
        interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR,
    )
    square = np.full((_INPUT, _INPUT, 3), 114, dtype=np.float32)
    square[:small.shape[0], :small.shape[1]] = small[:, :, ::-1]  # the model expects BGR
    _net.setInput(square.transpose(2, 0, 1)[None])
    out = _net.forward().reshape(-1, 85)

    confidence = out[:, 4] * out[:, 5 + _BIRD]
    keep = confidence >= MIN_CONFIDENCE
    out, grid, confidence = out[keep], _GRID[keep], confidence[keep]
    centers = (out[:, :2] + grid[:, :2]) * grid[:, 2:] / scale
    sizes = np.exp(out[:, 2:4]) * grid[:, 2:] / scale
    corners = centers - sizes / 2
    rects = np.hstack([corners, sizes]).tolist()
    best = np.array(cv2.dnn.NMSBoxes(rects, confidence.tolist(), MIN_CONFIDENCE, _SAME_BIRD), dtype=int).ravel()
    return [
        (left + rects[i][0], top + rects[i][1], left + rects[i][0] + rects[i][2],
         top + rects[i][1] + rects[i][3], float(confidence[i]))
        for i in best
    ]


def _distance(box: Box, x: float, y: float) -> float:
    return float(np.hypot(max(box[0] - x, 0, x - box[2]), max(box[1] - y, 0, y - box[3])))


def find_bird(
    rgb: np.ndarray, focus: Sequence[Tuple[float, float, float, float]]
) -> Optional[Tuple[float, float, float, float]]:
    """
    The bird that the camera was pointed at: the one at the focus points, or else the one
    nearest to them. Returns (center x, center y, width, height) as fractions of the frame,
    like a focus point, or None if no bird is found.

    Small birds vanish when the whole photo is shrunk to fit the model, so if there is no
    bird at the focus points, look again at ever smaller squares around them.
    """
    h, w = rgb.shape[:2]
    x = float(np.mean([p[0] for p in focus])) * w
    y = float(np.mean([p[1] for p in focus])) * h

    found: List[Box] = []
    for part in (1, 2, 4):
        if part == 1:
            birds = detect_birds(rgb)
        else:
            size = min(h, w) // part
            if size < 1:
                break
            left = int(np.clip(x - size / 2, 0, w - size))
            top = int(np.clip(y - size / 2, 0, h - size))
            birds = detect_birds(rgb, left, top, size)
        found += birds
        if any(_distance(b, x, y) == 0 for b in birds):
            break
    if not found:
        return None

    bird = min(found, key=lambda b: (_distance(b, x, y), -b[4]))
    x0, x1 = np.clip([bird[0], bird[2]], 0, w) / w
    y0, y1 = np.clip([bird[1], bird[3]], 0, h) / h
    return (float(x0 + x1) / 2, float(y0 + y1) / 2, float(x1 - x0), float(y1 - y0))
