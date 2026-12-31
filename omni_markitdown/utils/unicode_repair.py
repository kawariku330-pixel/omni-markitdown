"""文字コード表が欠けた PDF の「�」を、その文字だけ OCR で埋める

MinerU の「文字コードの対応が壊れた行だけを OCR で読み直す」という考え方を参考にした
（コードは使っていない）。行ごと置き換えると、正しく取れている文字まで OCR の読み違いで
上書きしてしまうので、壊れた文字の位置だけを、前後が一致する OCR の行から持ってくる。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import replace
from typing import List, Sequence

from omni_markitdown.utils.pdf_text import PLine

# 私用領域のうち F000〜F0FF は記号フォント（Wingdings など）の正常な文字なので含めない
BROKEN_RE = re.compile("[\ufffd\ue000-\uefff\uf100-\uf8ff]+")
MIN_MATCH = 0.6  # 壊れていない文字のうち、OCR の行と一致すべき割合


def count_broken(text: str) -> int:
    return sum(len(m) for m in BROKEN_RE.findall(text))


def _ocr_text_at(line: PLine, blocks: Sequence, scale: float) -> str:
    """行と同じ位置にある OCR の行の文字（左から順につなぐ）"""
    x0, y0, x1, y1 = (v * scale for v in line.bbox)
    hits = []
    for b in blocks:
        bx0, by0, bx1, by1 = b.bbox
        dy = min(y1, by1) - max(y0, by0)
        if not b.is_vertical and dy >= 0.5 * min(y1 - y0, by1 - by0) and min(x1, bx1) > max(x0, bx0):
            hits.append(b)
    return "".join(b.text for b in sorted(hits, key=lambda b: b.bbox[0]))


def _fill(text: str, ocr: str) -> str:
    good = len(BROKEN_RE.sub("", text))
    sm = difflib.SequenceMatcher(None, text, ocr, autojunk=False)
    if not good or sum(m.size for m in sm.get_matching_blocks()) < good * MIN_MATCH:
        return text
    out: List[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        part = text[i1:i2]
        # 壊れた文字だけの部分が、同じ字数の OCR の文字に当たるときだけ埋める
        if tag == "replace" and i2 - i1 == j2 - j1 and BROKEN_RE.fullmatch(part):
            part = ocr[j1:j2]
        out.append(part)
    return "".join(out)


def repair_line(line: PLine, blocks: Sequence, scale: float) -> PLine:
    """行の中の壊れた文字を OCR の行（blocks。座標は scale 倍）で埋める。直せなければ同じ行を返す"""
    if line.vertical or not BROKEN_RE.search(line.text):
        return line
    fixed = _fill(line.text, _ocr_text_at(line, blocks, scale))
    if fixed == line.text:
        return line
    # 文字の大きさなどの情報（spans）にも同じ直しを入れる。1文字ずつ順に対応させる
    filled = iter(f for o, f in zip(line.text, fixed) if BROKEN_RE.match(o))
    spans = line.spans
    if count_broken("".join(t for t, _, _ in spans)) == count_broken(line.text):
        spans = tuple((BROKEN_RE.sub(lambda m: "".join(next(filled) for _ in m.group(0)), t), s, f) for t, s, f in spans)
    return replace(line, text=fixed, spans=spans)
