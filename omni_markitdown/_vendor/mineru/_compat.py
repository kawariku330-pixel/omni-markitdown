"""写したコードが使う小さな部品（omni-markitdown で書いたもの。MinerU では DocVortex と独自の実行部が担う）"""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np


def ort_session(path, threads: int = 0):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.log_severity_level = 3
    if threads:
        options.intra_op_num_threads = threads
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def rgb_to_bgr(img: np.ndarray) -> np.ndarray:
    return img[:, :, 2::-1].copy(order="C")


def normalize_to_int_bbox(box, image_size=None):
    """外側へ丸めた整数の枠。画像の外を切り落とし、面積が無くなれば None"""
    x0, y0, x1, y1 = (float(v) for v in box)
    if not all(map(math.isfinite, (x0, y0, x1, y1))):
        return None
    x0, y0, x1, y1 = math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)
    if image_size is not None:
        h, w = image_size
        x0, x1 = (min(max(v, 0), w) for v in (x0, x1))
        y0, y1 = (min(max(v, 0), h) for v in (y0, y1))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def gray_image(image: np.ndarray, *, color_order: str = "rgb") -> np.ndarray:
    import cv2

    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY if color_order == "bgr" else cv2.COLOR_RGB2GRAY)


def resize_image(image: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    import cv2

    return cv2.resize(image, size, interpolation=cv2.INTER_LINEAR)


def morphology(image: np.ndarray, kernel: tuple[int, int], *, operation: str) -> np.ndarray:
    import cv2

    op = {"dilate": cv2.MORPH_DILATE, "erode": cv2.MORPH_ERODE, "close": cv2.MORPH_CLOSE}[operation]
    return cv2.morphologyEx(image, op, cv2.getStructuringElement(cv2.MORPH_RECT, kernel))


def warp_image(image: np.ndarray, matrix: np.ndarray, size: tuple[int, int], *,
               interpolation: str = "linear", border: str = "constant", value: float = 0) -> np.ndarray:
    import cv2

    assert interpolation == "linear" and border == "constant"
    return cv2.warpPerspective(image, matrix, size, flags=cv2.INTER_LINEAR, borderValue=(value,) * 3)


def label_components(mask: np.ndarray):
    """八方向でつながる黒のかたまり。(個数, ラベル, x・y・幅・高さ・面積)。背景を含む"""
    import cv2

    return cv2.connectedComponentsWithStats(mask, connectivity=8)[:3]


def join_cell_lines(lines: Iterable[str]) -> str:
    """マスの中の行をつなぐ。日本語どうしは詰め、英数字どうしは空ける"""
    out = ""
    for line in lines:
        if out and line and out[-1].isascii() and line[0].isascii():
            out += " "
        out += line
    return out
