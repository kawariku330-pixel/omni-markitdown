"""傾いたスキャンをまっすぐにしてから OCR に渡す

ndlocr-lite は行を水平・垂直の枠で切り出すため、傾くと隣の行が混ざって急に読めなくなる
（実測の文字の誤り率、4ページの平均: 2°で 2.0%、3°で 8.3%、5°で 50.3%。直すとどれも約 0.2%）。
行と行間の濃淡が最もくっきりする角度を探して直す。台形のゆがみ・横倒し・逆さまは直せない。
レイアウト認識モデル（`--download-models`）があるときは、page_layout.py が先に使われる。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import List, Optional, Sequence

from omni_markitdown.utils.ocr_vision import _cv

MAX_ANGLE = 10.0
MIN_CORRECTION = 1.5   # これより小さい傾きは OCR に影響しないので、画像を触らない
MIN_CONTRAST = 1.5     # 最もよい角度の濃淡が、他の角度の中央値のこれ倍以上あるときだけ信用する
_WORK_SIDE = 1000


def estimate_skew(gray) -> float:
    """白地に黒の画像の傾き（度。反時計回りが正）。文字の行が見つからなければ 0"""
    cv2, np = _cv()
    if cv2 is None:
        return 0.0
    scale = _WORK_SIDE / max(gray.shape)
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if not bw.any() or bw.mean() > 127:
        return 0.0
    h, w = bw.shape

    def scores(angle: float):
        m = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)
        rot = cv2.warpAffine(bw, m, (w, h), flags=cv2.INTER_LINEAR)
        # 横書きは行ごと、縦書きは列ごとの黒の量。行と行間がくっきり分かれるほど差が大きい
        return [float(np.square(np.diff(rot.sum(axis=ax, dtype=np.float64))).sum()) for ax in (1, 0)]

    coarse = np.arange(-MAX_ANGLE, MAX_ANGLE + 0.01, 0.5)
    table = np.array([scores(a) for a in coarse])
    contrast = table.max(axis=0) / np.maximum(np.median(table, axis=0), 1e-9)
    axis = int(contrast.argmax())
    if contrast[axis] < MIN_CONTRAST:
        return 0.0
    best = float(coarse[table[:, axis].argmax()])
    if abs(best) >= MAX_ANGLE:
        return 0.0  # 探す範囲の端は、本当の山ではないかもしれない
    fine = np.arange(best - 0.4, best + 0.41, 0.1)
    return round(float(fine[int(np.argmax([scores(a)[axis] for a in fine]))]), 1) + 0.0


@dataclass
class Deskewed:
    path: Path
    angle: float
    matrix: object  # 元の画像の座標 → まっすぐにした画像の座標（2×3。遠近も直すときは 3×3）

    def move_lines(self, lines: Sequence) -> List:
        """文字層の行の枠を、まっすぐにした画像の座標へ移す"""
        m = [list(row) for row in self.matrix] + ([[0, 0, 1]] if len(self.matrix) == 2 else [])

        def move(x, y):
            d = m[2][0] * x + m[2][1] * y + m[2][2]
            return tuple((m[i][0] * x + m[i][1] * y + m[i][2]) / d for i in (0, 1))
        out = []
        for ln in lines:
            x0, y0, x1, y1 = ln.bbox
            w, h = x1 - x0, y1 - y0
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            nx, ny = move(cx, cy)
            (ax, ay), (bx, by) = move(cx + 1, cy), move(cx, cy + 1)
            ux, uy, vx, vy = ax - nx, ay - ny, bx - nx, by - ny  # 横・縦に1進むと、どこへ動くか
            if abs(uy) > abs(ux):  # 横倒しのページは、枠の縦と横が入れ替わる
                w, h, ux, uy, vx, vy = h, w, vx, vy, ux, uy
            su, sv = math.hypot(ux, uy), math.hypot(vx, vy)
            nw = w * su
            nh = max(h * sv - nw * abs(uy) / su, h * sv * 0.3)  # 傾いた行を囲む枠は、傾きの分だけ高い
            out.append(replace(ln, bbox=(nx - nw / 2, ny - nh / 2, nx + nw / 2, ny + nh / 2)))
        return out


def deskew_file(src: Path, dst: Path) -> Optional[Deskewed]:
    """傾いていれば、まっすぐにした画像を dst に書く。直す必要が無ければ None"""
    cv2, np = _cv()
    if cv2 is None:
        return None
    try:
        img = cv2.imdecode(np.fromfile(str(src), np.uint8), cv2.IMREAD_COLOR)
    except OSError:
        return None
    if img is None:
        return None
    angle = estimate_skew(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    if abs(angle) < MIN_CORRECTION:
        return None
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)
    # 角が切れないように画像を広げる
    c, s = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(math.ceil(w * c + h * s)), int(math.ceil(h * c + w * s))
    m[0, 2] += (nw - w) / 2
    m[1, 2] += (nh - h) / 2
    out = cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
    cv2.imencode(".png", out)[1].tofile(str(dst))
    return Deskewed(dst, angle, m)
