"""ndlocr-lite が途中を読み飛ばした行を見つけて、読み直す

ndlocr-lite は1行をまとめて読むので、行の途中が抜けることがある。抜けた文は自然につながって見える
ことがあり、読んでも気づきにくい。同じページのほかの行と比べて、長さの割に文字が少ない行だけを、
行全体（100字用のモデル）と、分割した画像の両方で読み直し、結果が一致したときだけ置き換える。
"""

from __future__ import annotations

import statistics
from difflib import SequenceMatcher
from typing import List, Sequence, Tuple

from omni_markitdown.utils import line_reader
from omni_markitdown.utils.ocr_post import _weighted_len

SUSPECT = 1.2      # 1文字あたりの長さが、ページの普通の行のこれ倍以上なら読み直す
DOUBTFUL = 1.35    # 読み直しても決められないとき、これ倍以上なら照合リストに出す
AGREE = 0.9        # 2つの読みが一致したとみなす割合
KEEP = 0.9         # 元の行の文字のうち、読み直した行にも同じ順で残っているべき割合
_DEFAULT_PITCH = 0.85


def _pack(text: str) -> str:
    return "".join(text.split())


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, _pack(a), _pack(b), autojunk=False).ratio()


def _kept(old: str, new: str) -> float:
    old, new = _pack(old), _pack(new)
    same = sum(m.size for m in SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks())
    return same / max(len(old), 1)


def _pitch(b) -> float:
    x0, y0, x1, y1 = b.bbox
    length, size = (y1 - y0, x1 - x0) if b.is_vertical else (x1 - x0, y1 - y0)
    return length / size / max(_weighted_len(_pack(b.text)), 1) if size > 0 else 0.0


def _split(crop, parts: int) -> List:
    """文字を切らないよう、分けたい位置の近くで最も黒の少ない列で切る"""
    import cv2

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = (gray <= level).sum(axis=0)
    cuts = [0]
    for i in range(1, parts):
        c = w * i // parts
        cuts.append(min(range(max(c - h, cuts[-1] + 1), min(c + h, w - 1)),
                        key=lambda x: (ink[max(0, x - 2):x + 3].sum(), abs(x - c))))
    return [crop[:, a:b] for a, b in zip(cuts, cuts[1:] + [w])]


def fill_skipped(blocks: Sequence, image) -> Tuple[List, List]:
    """読み飛ばしを補った行と、決められなかった行を返す（補った行の text は書き換える）"""
    lines = [b for b in blocks if len(_pack(b.text)) >= 8]
    usual = statistics.median(map(_pitch, lines)) if len(lines) >= 4 else _DEFAULT_PITCH
    filled: List = []
    doubtful: List = []
    for b in blocks:
        x0, y0, x1, y1 = (max(0, int(v)) for v in b.bbox)
        length, size = (y1 - y0, x1 - x0) if b.is_vertical else (x1 - x0, y1 - y0)
        if len(_pack(b.text)) < 4 or length < 10 * size or _pitch(b) < SUSPECT * usual:
            continue
        if not line_reader.ready():
            break
        crop = image[y0:y1, x0:x1]
        if min(crop.shape[:2]) < 4:
            continue
        if b.is_vertical:
            import cv2

            crop = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
        reads = [line_reader.read_line(crop, 100)]
        reads += ["".join(line_reader.read_line(p) for p in _split(crop, n)) for n in (2, 3)]
        longer = [r for r in reads if len(_pack(r)) >= len(_pack(b.text)) + 2 and _kept(b.text, r) >= KEEP]
        agreed = next((r for i, r in enumerate(longer) for s in longer[i + 1:] if _similar(r, s) >= AGREE), None)
        if agreed:
            b.text = agreed
            filled.append(b)
        elif _pitch(b) >= DOUBTFUL * usual and sum(_similar(r, b.text) >= AGREE for r in reads) < 2:
            doubtful.append(b)
    return filled, doubtful
