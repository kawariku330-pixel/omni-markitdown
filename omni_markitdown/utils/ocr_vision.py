"""OCR の画像側の補助: チェック欄（☑／☐）の判定と、罫線の表の検出

ndlocr-lite は文字列と行の枠しか返さないので、書式（フォーム）で大事な
「どの欄に印が付いているか」「どの文字がどのマスに入っているか」が失われる。
ここでは原本の画像を見て、それを補う。

- チェック欄: OCR が □・口・図・凹 などと読んだ文字の位置を、行の枠から見積もり、
  画像の中の四角い枠を探す。枠の中が塗られていれば ☑、白ければ ☐。
  枠が見つからなければ、字形から決めるか（□→☐）、そのまま残す（口座の「口」など）。
- 罫線の表: 長い横線・縦線を画像から取り出し、格子になっている部分を表とみなす。
  行の中心がどのマスに入るかで、Markdown の表に組み直す。

opencv（pip install -e ".[ocr]"）が無いときは何もしない。
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

BBox = Tuple[float, float, float, float]

# OCR がチェック欄をどう読むか（実測: 東京地裁の照会書など）
CHECKED_GLYPHS = set("☑☒✓✔図凹回団囗")
UNCHECKED_GLYPHS = set("□☐")
AMBIGUOUS_GLYPHS = set("口ロ")
# 印の付いた欄をこう読むこともある（普通の字でもあるので、画像で塗られた枠が見つかったときだけ ☑ にする）
MARKED_MISREADS = set("必区凶四↑レ")
BOX_GLYPHS = CHECKED_GLYPHS | UNCHECKED_GLYPHS | AMBIGUOUS_GLYPHS
CHECKED, UNCHECKED, UNSURE = "☑", "☐", "☐？"

# 枠の中の黒の割合がこれ以上なら印あり
FILL_CHECKED = 0.24
FILL_EMPTY = 0.18


def _cv():
    try:
        import cv2  # noqa: F401
        import numpy as np  # noqa: F401
        return cv2, np
    except Exception:
        return None, None


def load_binary(image_path: Path):
    """画像を白黒（文字=1）にして返す。opencv が無ければ None"""
    cv2, np = _cv()
    if cv2 is None:
        return None
    data = np.fromfile(str(image_path), np.uint8)
    gray = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return None
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return bw


# --------------------------------------------------------------------------
# チェック欄
# --------------------------------------------------------------------------

@dataclass
class Box:
    x: int
    y: int
    w: int
    h: int
    fill: float  # 枠の内側の黒の割合
    nested: bool = False  # 内側にもう1つ四角がある（「回」の字の形）

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


def find_frame_boxes(bw, size: float) -> List[Box]:
    """画像の中の小さな四角い枠（一辺 size 前後）を探す。

    横線・縦線だけを取り出してから輪郭を取るので、チェックの斜めの線や、
    枠に重なった手書きのレ点があっても枠の形は残る。"""
    cv2, np = _cv()
    if cv2 is None or bw is None:
        return []
    k = max(5, int(size * 0.4))
    hmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)))
    vmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k)))
    frame = cv2.dilate(cv2.bitwise_or(hmask, vmask), np.ones((2, 2), np.uint8))
    cnts, _ = cv2.findContours(frame, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes: List[Box] = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        if not (0.4 * size <= w <= 1.5 * size and 0.4 * size <= h <= 1.5 * size):
            continue
        if not 0.7 <= w / h <= 1.4:
            continue
        # 4辺がそろっていること（漢字の「口」の一部の線だけ、などを除く）
        fr = frame[y:y + h, x:x + w] > 0
        m = max(1, int(min(w, h) * 0.18))
        sides = [fr[:m].any(axis=0).mean(), fr[-m:].any(axis=0).mean(),
                 fr[:, :m].any(axis=1).mean(), fr[:, -m:].any(axis=1).mean()]
        # 4辺のうち3辺はほぼ全部あり、残りの1辺も3割以上あること
        # （細い線が少し傾いていると、1辺が途切れて取り出されることがある）
        ss = sorted(sides)
        if ss[1] < 0.7 or ss[0] < 0.3:
            continue
        # 枠の内側（枠線のにじみを避けて、四辺から2割ずつ内側）を見る
        mi = max(2, int(min(w, h) * 0.22))
        inner = bw[y + mi:y + h - mi, x + mi:x + w - mi] > 0
        lines_in = frame[y + mi:y + h - mi, x + mi:x + w - mi] > 0
        if inner.size and inner.any():
            fill = float(inner.mean())
            # 内側の黒がほとんど縦線・横線＝「回」のような二重の四角（レ点は斜めの線が混ざる）
            hv_ratio = float((inner & lines_in).sum()) / float(inner.sum())
        else:
            fill, hv_ratio = 0.0, 0.0
        nested = hv_ratio >= 0.75 and 0.2 <= fill < 0.6  # 空の枠の線のにじみは「回」と見ない
        boxes.append(Box(x, y, w, h, fill, nested))
    # 同じ枠の内側・外側の輪郭を1つにする
    boxes.sort(key=lambda b: (b.y, b.x))
    out: List[Box] = []
    for b in boxes:
        if any(abs(b.cx - o.cx) < size * 0.4 and abs(b.cy - o.cy) < size * 0.4 for o in out):
            continue
        out.append(b)
    return out


def _char_centers(text: str, bbox: BBox, vertical: bool) -> List[float]:
    """行の枠と文字数から、各文字の中心の位置（横書きは x、縦書きは y）を見積もる。
    半角の英数字は全角の半分の幅として数える"""
    weights = [0.5 if ord(ch) < 0x2E80 and ch not in BOX_GLYPHS else 1.0 for ch in text]
    total = sum(weights) or 1.0
    x0, y0, x1, y1 = bbox
    start, length = (y0, y1 - y0) if vertical else (x0, x1 - x0)
    centers, acc = [], 0.0
    for w in weights:
        centers.append(start + (acc + w / 2) / total * length)
        acc += w
    return centers


# 漢字として使われる字（字の形が四角いので、画像の枠だけではチェック欄と見分けられない）
KANJI_GLYPHS = set("図凹回団囗口ロ")
# 「口座」「回収」「図面」「団体」のように、後ろに続くと語になる字
_KANJI_AFTER_BOXLIKE = set("座調頭述実径腔数論癖止紅火答語伝車上元先"
                           "収答数目復避転路覧顧想帰線送付状診転忌"
                           "面書表形式解示柄鑑"
                           "体地結員長交"
                           "外内約利裏銭出蓋角唇臭振")


def _ambiguous_is_word(text: str, i: int) -> bool:
    """「口座」「入口」「今回」「回収」のように、口・回・図などが語の一部らしいか"""
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if nxt in _KANJI_AFTER_BOXLIKE:
        return True
    if text[i + 1:i + 3] in _OPTION_WORDS or text[i + 1:i + 4] in _OPTION_WORDS:
        return False  # 「□ある□ない」の並び
    if text[i] == "図" and nxt and nxt in "るりれらっろ":
        return True  # 「図る」「図れる」「図った」
    if prev and ("一" <= prev <= "鿿" or prev.isdigit() or prev in "々〇一二三四五六七八九十第毎前次各"):
        return True
    # 口・ロは普通の字としてよく使う（口外・口頭・人口）。行頭か、空白・かっこ・区切りの直後か、
    # 直前もチェック欄のときだけチェック欄とみなす
    if text[i] in AMBIGUOUS_GLYPHS and prev and prev not in " 　(（)）/／・、,，:：" and prev not in BOX_GLYPHS:
        return True
    if text[i] == "ロ" and (("゠" <= prev <= "ヿ") or ("゠" <= nxt <= "ヿ")):
        return True  # カタカナ語の「ロ」
    return False


@dataclass
class CheckboxResult:
    text: str
    unsure: List[str] = field(default_factory=list)  # 要確認にした欄の前後の文字


def _box_state(b: Box, ch: str) -> str:
    if b.nested:
        return ch  # 「回」の字の形。チェック欄ではない
    if b.fill >= FILL_CHECKED:
        return CHECKED
    if b.fill < FILL_EMPTY:
        return UNCHECKED
    return CHECKED if ch in CHECKED_GLYPHS else UNSURE


def _align_in_order(idx: Sequence[int], cand: Sequence[Box], centers: Sequence[float], vertical: bool,
                    limit: float) -> Dict[int, Box]:
    """字と枠を、左から右への順番を保ったまま結ぶ（できるだけ多く、位置のずれはできるだけ小さく）。
    字の位置は文字数からの見積もりなので、長い行・空白の多い行ではずれる。順番を保てば、ずれていても結べる"""
    n, m = len(idx), len(cand)
    NEG = float("-inf")
    # score[i][j]: 先頭から i 字・j 枠まで見たときの最良の点数
    score = [[NEG] * (m + 1) for _ in range(n + 1)]
    back: Dict[Tuple[int, int], Tuple[int, int, bool]] = {}
    score[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            cur = score[i][j]
            if cur == NEG:
                continue
            if i < n and cur > score[i + 1][j]:  # 字を飛ばす
                score[i + 1][j] = cur
                back[(i + 1, j)] = (i, j, False)
            if j < m and cur > score[i][j + 1]:  # 枠を飛ばす
                score[i][j + 1] = cur
                back[(i, j + 1)] = (i, j, False)
            if i < n and j < m:
                d = abs((cand[j].cy if vertical else cand[j].cx) - centers[idx[i]])
                if d <= limit:
                    v = cur + 1000.0 - d / max(limit, 1e-6)
                    if v > score[i + 1][j + 1]:
                        score[i + 1][j + 1] = v
                        back[(i + 1, j + 1)] = (i, j, True)
    pairs: Dict[int, Box] = {}
    i, j = n, m
    while (i, j) in back:
        pi, pj, matched = back[(i, j)]
        if matched:
            pairs[idx[pi]] = cand[pj]
        i, j = pi, pj
    return pairs


def _move_leading_box(text: str, frames: Sequence[Box], start: float, pitch: float, vertical: bool) -> str:
    """行頭に枠があるのに、OCR が行頭の □ を途中の □ の隣に置いて読んだ（「判決宣告のみ□□弁論…」）ときは行頭へ戻す"""
    if not text or text[0] in BOX_GLYPHS or not frames:
        return text
    first = min((b.cy if vertical else b.cx) for b in frames)
    if first - start > pitch * 1.2:
        return text
    for i in range(1, len(text) - 1):
        if text[i] in BOX_GLYPHS and text[i + 1] in BOX_GLYPHS:
            return text[i] + text[:i] + text[i + 1:]
    return text


def resolve_checkboxes(text: str, bbox: BBox, vertical: bool, boxes: Sequence[Box],
                       line_size: float) -> CheckboxResult:
    """1行の中のチェック欄らしい文字を ☑／☐ に置き換える"""
    if not any(ch in BOX_GLYPHS for ch in text):
        return CheckboxResult(text)
    x0, y0, x1, y1 = bbox
    start, end = (y0, y1) if vertical else (x0, x1)
    pitch = (end - start) / max(1, len(text))
    # この行の帯の中（行の頭から尻まで）にある枠だけを候補にする
    margin = max(pitch, line_size * 0.5)
    if vertical:
        cand = [b for b in boxes if x0 - line_size * 0.3 <= b.cx <= x1 + line_size * 0.3
                and start - margin <= b.cy <= end + margin]
    else:
        cand = [b for b in boxes if y0 - line_size * 0.3 <= b.cy <= y1 + line_size * 0.3
                and start - margin <= b.cx <= end + margin]
    cand.sort(key=lambda b: b.cy if vertical else b.cx)
    text = _move_leading_box(text, cand, start, pitch, vertical)
    # 語の一部（「口座」「今回」など。字の形そのものが枠に見える）は対象にしない。
    # □ が3つ以上続くところは、漢字を四角と読み違えた可能性が高い（「巡回相談」→「□□□□談」）ので変えない
    runs = {m.start() + k for m in re.finditer(f"[{''.join(sorted(BOX_GLYPHS))}]{{3,}}", text)
            for k in range(m.end() - m.start())}
    idx = [i for i, ch in enumerate(text)
           if ch in BOX_GLYPHS and i not in runs and not (ch in KANJI_GLYPHS and _ambiguous_is_word(text, i))]
    # 「必有期拘禁刑」の「必」のような読み違い: 行頭か空白・かっこの直後にあるものだけ候補にする
    extra = [i for i, ch in enumerate(text) if ch in MARKED_MISREADS
             and (i == 0 or text[i - 1] in " 　(（/／") and i + 1 < len(text)]
    chars = list(text)
    unsure: List[str] = []
    if not idx:
        return CheckboxResult(text)

    # 字と枠の距離の上限（字の位置は文字数からの見積もりなので、3文字分までのずれは許す）
    limit = max(pitch, line_size) * 3
    centers = _char_centers(text, bbox, vertical)
    pos = lambda bx: bx.cy if vertical else bx.cx  # noqa: E731
    pairs: Dict[int, Box] = {}
    if len(idx) == len(cand) and not extra and all(
            abs(pos(bx) - centers[i]) <= limit for i, bx in zip(idx, cand)):
        # 字の数と枠の数が同じで、どれも近くにあれば、左（縦書きは上）から順に1対1で結ぶ
        pairs = dict(zip(idx, cand))
    elif cand:
        # 「必」のような読み違いの字も一緒に並べて、順番を保ったまま結ぶ
        pairs = _align_in_order(sorted(idx + extra), cand, centers, vertical, limit)
    for i in extra:
        bx = pairs.pop(i, None)
        if bx is not None and bx.fill >= FILL_CHECKED and not bx.nested:
            chars[i] = CHECKED

    for i in idx:
        ch = text[i]
        if i in pairs:
            chars[i] = _box_state(pairs[i], ch)
            if chars[i] == UNSURE:
                unsure.append(text[max(0, i - 4):i + 8])
            continue
        # 枠が見つからない（レ点で枠の線が途切れたなど）: 字の形で決める
        if ch in UNCHECKED_GLYPHS:
            chars[i] = UNCHECKED
        elif ch in "☑☒✓✔":
            chars[i] = CHECKED
        elif ch in CHECKED_GLYPHS and i + 1 < len(text) and _looks_option_start(text, i):
            # 「図ない」「凹不明」のように、選択肢の頭にある字は印ありの欄と見る
            chars[i] = CHECKED
            unsure.append(text[max(0, i - 4):i + 8])
    return CheckboxResult("".join(chars), unsure)


_OPTION_WORDS = ("ある", "ない", "あり", "なし", "不明", "有", "無", "判明", "調査", "条件", "全く", "被告", "原告", "その他",
                 "はい", "いいえ", "済", "未", "可", "否", "同意", "希望")


def _looks_option_start(text: str, i: int) -> bool:
    rest = text[i + 1:i + 4]
    return any(rest.startswith(w) for w in _OPTION_WORDS)


def apply_checkboxes(blocks, bw, line_size: float) -> List[str]:
    """ブロックの文字列の中のチェック欄を置き換える。要確認の欄の前後の文字を返す"""
    if not any(any(ch in BOX_GLYPHS for ch in b.text) for b in blocks):
        return []
    boxes = find_frame_boxes(bw, line_size) if bw is not None else []
    unsure: List[str] = []
    for b in blocks:
        if not any(ch in BOX_GLYPHS for ch in b.text):
            continue
        r = resolve_checkboxes(b.text, b.bbox, b.is_vertical, boxes, line_size)
        b.text = r.text
        unsure.extend(r.unsure)
    return unsure


# --------------------------------------------------------------------------
# 罫線の表
# --------------------------------------------------------------------------

@dataclass
class RuledTable:
    bbox: BBox
    xs: List[float]  # 縦線の x（左から）
    ys: List[float]  # 横線の y（上から）

    def cell_of(self, x: float, y: float) -> Optional[Tuple[int, int]]:
        if not (self.xs[0] <= x <= self.xs[-1] and self.ys[0] <= y <= self.ys[-1]):
            return None
        col = max(i for i, v in enumerate(self.xs[:-1]) if v <= x)
        row = max(i for i, v in enumerate(self.ys[:-1]) if v <= y)
        return row, col


def _merge_positions(values: Sequence[float], tol: float) -> List[float]:
    out: List[List[float]] = []
    for v in sorted(values):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [statistics.mean(g) for g in out]


def find_ruled_tables(bw, line_size: float) -> List[RuledTable]:
    """長い横線・縦線でできた格子（2行×2列以上）を探す"""
    cv2, np = _cv()
    if cv2 is None or bw is None:
        return []
    H, W = bw.shape
    hk = max(int(W * 0.08), int(line_size * 4))
    vk = max(int(line_size * 1.2), 10)
    hmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (hk, 1)))
    vmask = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, vk)))
    grid = cv2.dilate(cv2.bitwise_or(hmask, vmask), np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tables: List[RuledTable] = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        if w < W * 0.2 or h < line_size * 2:
            continue
        sub_h = hmask[y:y + h, x:x + w] > 0
        sub_v = vmask[y:y + h, x:x + w] > 0
        # 横線: その行の黒が枠の幅の6割以上
        rows = [y + i for i in range(h) if sub_h[i].mean() >= 0.6]
        cols = [x + j for j in range(w) if sub_v[:, j].mean() >= 0.6]
        ys = _merge_positions(rows, line_size * 0.5)
        xs = _merge_positions(cols, line_size * 0.5)
        if len(ys) >= 3 and len(xs) >= 3:
            tables.append(RuledTable((x, y, x + w, y + h), xs, ys))
    return tables


def table_markdown(cells: Dict[Tuple[int, int], List[str]], n_rows: int, n_cols: int) -> str:
    rows = []
    for r in range(n_rows):
        row = [" ".join(cells.get((r, c), [])).replace("|", "｜").strip() for c in range(n_cols)]
        if any(row):
            rows.append(row)
    if len(rows) < 2:
        return ""
    # 中身の無い列は落とす
    keep = [c for c in range(n_cols) if any(r[c] for r in rows)]
    rows = [[r[c] for c in keep] for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join("---" for _ in keep) + " |"]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)
