"""文字層を「第2の OCR」として使い、NDLOCR-Lite の読み飛ばし・読み落としを補う

スキャナ（ScanSnap など）やスマホ（iOS）でスキャンした PDF には、見えない文字層が付いていることが多い。
文字層は段組が崩れたり字を読み違えたりするので、そのまま本文には使えないが、
NDLOCR-Lite が「行の枠は正しいのに文字列の途中を読み飛ばす」ときの穴埋めには役に立つ。

ここでは OCR の行ごとに、同じ高さにある文字層の行を探して照らし合わせ、次のときだけ文字層から持ち込む。
- 読み飛ばし: OCR の行が文字層の行より明らかに短い（4文字以上かつ1.25倍以上）。
  OCR の3文字の並びの半分以上が文字層にあるとき（同じ行だと言えるとき）だけ、抜けた中間部分を差し込む
- 行頭の番号: 「エ」「(ア)」「ⅰ」などが OCR で抜けていて、残りが一致するとき
- 丸ごと読まれなかった行: 近くに OCR の行が無く、3文字の並びの半分以上がそのページの OCR の文字に出てくるもの
  （手書きの読み違いのような文字列を持ち込まないため）
- 重複枠: 2行分の高さの枠で、すぐ上下の行と同じ文字列を出しているものは先に捨てる
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Set, Tuple

from omni_markitdown.utils.ocr_post import LABEL_STRONG_RE, LABEL_WEAK_RE, TEXT_LAYER_MISREADS, apply_misreads

BBox = Tuple[float, float, float, float]


@dataclass
class LayerLine:
    text: str
    bbox: BBox  # OCR の画像と同じ座標（ピクセル）


def text_layer_lines(page, scale: float) -> List[LayerLine]:
    """PyMuPDF のページから文字層の行を取り出す（座標は scale 倍＝OCR 画像のピクセル）"""
    out: List[LayerLine] = []
    d = page.get_text("dict")
    for block in d.get("blocks", []):
        for line in block.get("lines", []):
            # 横書きの行だけ（縦書きの文字層は行の向きの扱いが違うので使わない）
            if abs(line.get("dir", (1, 0))[1]) > 0.1:
                continue
            text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            if not text:
                continue
            x0, y0, x1, y1 = line["bbox"]
            out.append(LayerLine(apply_misreads(text, TEXT_LAYER_MISREADS),
                                 (x0 * scale, y0 * scale, x1 * scale, y1 * scale)))
    return out


def _trigrams(s: str) -> Set[str]:
    s = re.sub(r"\s", "", s)
    return {s[i:i + 3] for i in range(len(s) - 2)} if len(s) >= 3 else ({s} if s else set())


def _overlap_y(a: BBox, b: BBox) -> float:
    inter = min(a[3], b[3]) - max(a[1], b[1])
    return inter / max(1e-6, min(a[3] - a[1], b[3] - b[1]))


def _inside_x(inner: BBox, outer: BBox) -> float:
    inter = min(inner[2], outer[2]) - max(inner[0], outer[0])
    return inter / max(1e-6, inner[2] - inner[0])


def matching_layer_line(block, layer: Sequence[LayerLine]) -> Optional[LayerLine]:
    """OCR の行と同じ高さで、横がほぼ OCR の行に収まる文字層の行（いちばん長いもの）"""
    cands = [l for l in layer if _overlap_y(block.bbox, l.bbox) >= 0.5 and _inside_x(l.bbox, block.bbox) >= 0.7]
    if not cands:
        return None
    return max(cands, key=lambda l: len(l.text))


def splice_skipped(ocr: str, layer: str) -> str:
    """OCR の行が文字層より明らかに短いとき、抜けた中間部分を文字層から差し込む"""
    o, l = ocr.strip(), re.sub(r"\s+", "", layer)
    if len(l) < len(o) + 4 or len(l) < len(o) * 1.25:
        return ocr
    tri = _trigrams(o)
    if not tri or len(tri & _trigrams(l)) / len(tri) < 0.5:
        return ocr
    sm = difflib.SequenceMatcher(None, o, l, autojunk=False)
    out: List[str] = []
    ops = sm.get_opcodes()
    for k, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            out.append(o[i1:i2])
        elif tag == "insert":
            # 両側が一致している中間の抜けだけ差し込む（行の頭・尻の余分は持ち込まない）
            inner = 0 < k < len(ops) - 1 and ops[k - 1][0] == "equal" and ops[k + 1][0] == "equal"
            if inner and j2 - j1 >= 2:
                out.append(l[j1:j2])
        else:  # replace / delete は OCR を信じる
            out.append(o[i1:i2])
    return "".join(out)


def restore_label_prefix(ocr: str, layer: str) -> str:
    """行頭の番号（エ・(ア)・ⅰ など）が OCR で抜けていたら、文字層から戻す"""
    l = layer.strip()
    m = LABEL_STRONG_RE.match(l) or LABEL_WEAK_RE.match(l)
    if not m or not m.group(0).strip():
        return ocr
    label = m.group(0)
    if ocr.startswith(label.strip()):
        return ocr
    rest = re.sub(r"\s", "", l[len(label):])
    head = re.sub(r"\s", "", ocr)[:6]
    if len(head) >= 4 and rest.startswith(head):
        return label.strip() + ocr
    return ocr


def drop_repeat_frames(blocks, line_h: float) -> List:
    """2行分の高さの枠で、隣の行と同じ文字列を出しているものを捨てる"""
    keep = []
    for b in blocks:
        h = (b.bbox[2] - b.bbox[0]) if b.is_vertical else (b.bbox[3] - b.bbox[1])
        if line_h and h >= line_h * 1.7:
            twin = [o for o in blocks if o is not b and o.text == b.text
                    and _overlap_y(o.bbox, b.bbox) >= 0.8]
            if twin:
                continue
        keep.append(b)
    return keep


def crosscheck(blocks, layer: Sequence[LayerLine], line_h: float, make_block) -> Tuple[List, List[str]]:
    """OCR の行を文字層と照らし合わせて直す。直した内容の説明も返す

    make_block(text, bbox, after_block) は、丸ごと読まれなかった行を新しい行として作る関数"""
    notes: List[str] = []
    if not layer:
        return blocks, notes
    blocks = drop_repeat_frames(blocks, line_h)
    for b in blocks:
        if b.is_vertical:
            continue
        m = matching_layer_line(b, layer)
        if m is None:
            continue
        new = restore_label_prefix(splice_skipped(b.text, m.text), m.text)
        if new != b.text:
            notes.append(f"{b.text} → {new}")
            b.text = new

    # 丸ごと読まれなかった行
    vocab: Set[str] = set()
    for b in blocks:
        vocab |= _trigrams(b.text)
    added = []
    for l in layer:
        t = re.sub(r"\s+", "", l.text)
        if len(t) < 4:
            continue
        band = [b for b in blocks if _overlap_y(l.bbox, b.bbox) >= 0.3]
        # 同じ高さの OCR の行が、文字層の行の横幅の3割以上を覆っていれば「読めている」
        covered = sum(max(0.0, min(l.bbox[2], b.bbox[2]) - max(l.bbox[0], b.bbox[0])) for b in band)
        if covered >= 0.3 * max(1e-6, l.bbox[2] - l.bbox[0]):
            continue
        tri = _trigrams(t)
        if not tri or len(tri & vocab) / len(tri) < 0.5:
            continue
        # 近く（上下2行分）の OCR の行に同じ文字列がすでにあれば足さない（重複を防ぐ）
        h = l.bbox[3] - l.bbox[1]
        near: Set[str] = set()
        for b in blocks:
            if b.bbox[1] <= l.bbox[3] + 2 * h and b.bbox[3] >= l.bbox[1] - 2 * h:
                near |= _trigrams(b.text)
        if len(tri & near) / len(tri) >= 0.3:
            continue
        # 直前（上）にある OCR の行のあとに置く
        above = [b for b in blocks if b.bbox[1] <= l.bbox[1] and not b.is_vertical]
        anchor = max(above, key=lambda b: (b.bbox[1], b.bbox[0])) if above else None
        added.append(make_block(t, l.bbox, anchor))
        notes.append(f"（OCR が読まなかった行を文字層から補った）{t}")
    return blocks + added, notes
