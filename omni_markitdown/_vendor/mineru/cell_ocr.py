# Adapted from LynxTSR and RapidDoc (Apache-2.0), modified for MinerU. See lynxtsr/NOTICE.
# Modified for omni-markitdown from MinerU (commit 60228aa) mineru/model/table/rec/cell_ocr.py:
#   docvortex label_components replaced with ._compat (OpenCV); only ink_mask and text_lines are kept.
# License: see LICENSE.md in omni_markitdown/_vendor/mineru
"""两种表格模型共用的文字行定位和局部 OCR。"""

from collections.abc import Iterator, Sequence

import numpy as np

from ._compat import label_components

Box = tuple[int, int, int, int]


def ink_mask(grey: np.ndarray) -> np.ndarray:
    """以区域中位灰度为背景，标记对比明显的像素。"""
    if not grey.size:
        return np.zeros(grey.shape, dtype=bool)
    counts = np.bincount(grey.ravel(), minlength=256).cumsum()
    middle = np.searchsorted(counts, [(grey.size - 1) // 2, grey.size // 2], side="right")
    background = int(middle.sum() // 2)
    return (grey < background - 40) | (grey > background + 40)


def text_lines(grey: np.ndarray, bounds: Sequence[float], text_height: float | None) -> Iterator[Box]:
    """去除边缘表线和孤立噪点，找出空单元格中有墨迹的文字行。"""
    height, width = grey.shape
    x0, y0, x1, y1 = map(round, bounds)
    x0, y0 = max(0, x0 + 1), max(0, y0 + 1)
    x1, y1 = min(width, x1 - 1), min(height, y1 - 1)
    if x1 - x0 < 4 or y1 - y0 < 5:
        return
    cell = grey[y0:y1, x0:x1]
    lo, hi = int(cell.min()), int(cell.max())
    if hi - lo <= 40:
        return
    ink = ink_mask(cell)
    ink[ink.mean(axis=1) > 0.7, :] = False
    ink[:, ink.mean(axis=0) > 0.7] = False
    count, labels, stats = label_components(ink.astype(np.uint8))
    if count <= 1:
        return
    x, y, w, h, area = stats[1:].T
    touch = (x == 0) | (y == 0) | (x + w == ink.shape[1]) | (y + h == ink.shape[0])
    drop = np.r_[False, (area < 4) | (touch & ((w <= 2) | (h <= 2)))]
    ink[drop[labels]] = False

    rows = np.flatnonzero(ink.any(axis=1))
    if not len(rows):
        return
    for run in np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1):
        top, bottom = run[0], run[-1] + 1
        cols = np.flatnonzero(ink[top:bottom].any(axis=0))
        left, right = cols[0], cols[-1] + 1
        line_h, line_w = bottom - top, right - left
        if min(line_h, line_w) < 2 or max(line_h, line_w) < 4:
            continue
        if text_height is not None:
            n, _, parts = label_components(ink[top:bottom].astype(np.uint8))
            is_dash = n == 2 and line_w >= 0.6 * text_height
            if parts[1:, 2:4].max() < 0.35 * text_height and not is_dash:
                continue
        pad = max(2, round(0.25 * line_h))
        pad_y = max(5, pad) if line_h < 5 else pad
        yield (max(x0, x0 + left - pad), max(y0, y0 + top - pad_y), min(x1, x0 + right + pad), min(y1, y0 + bottom + pad_y))
