"""レイアウト認識モデルでページのゆがみを直し、表の場所を見つける

MinerU から写したコード（_vendor/mineru の PP-DocLayoutV4 と rectify）を使う。傾きに加えて、
スマホで撮ったときの台形のゆがみ、横倒し・逆さまも直せる。モデルが無いときは deskew.py を使う。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, Tuple

from omni_markitdown.utils import models
from omni_markitdown.utils.deskew import Deskewed, deskew_file
from omni_markitdown.utils.ocr_vision import _cv

BBox = Tuple[float, float, float, float]


@dataclass
class PageLayout:
    fixed: Optional[Deskewed]  # ゆがみを直した画像。直す必要が無ければ None
    tables: List[BBox]         # 表の場所（直したときは、直した画像の座標）


@lru_cache(maxsize=1)
def _model(path: str):
    from omni_markitdown._vendor.mineru.pp_doclayout_v4_onnx import PPDocLayoutV4LayoutModelONNX

    return PPDocLayoutV4LayoutModelONNX(path)


def _tilt(matrix, w: float, h: float) -> float:
    """直す前のページ中央での、文字の行の傾き（度。反時計回りが正）"""
    import numpy as np

    inv = np.linalg.inv(matrix)
    c = matrix @ (w / 2, h / 2, 1)
    p, q = (inv @ (c[0] / c[2] + dx, c[1] / c[2], 1) for dx in (0, 1))
    return round(-math.degrees(math.atan2(q[1] / q[2] - p[1] / p[2], q[0] / q[2] - p[0] / p[2])), 1) + 0.0


def analyze(src: Path, dst: Path, correct: bool = True) -> Optional[PageLayout]:
    """ページのゆがみを直した画像を dst に書き、表の場所を返す。モデルが使えなければ None"""
    cv2, np = _cv()
    if cv2 is None or not models.ready("layout"):
        return None
    from PIL import Image

    from omni_markitdown._vendor.mineru.rectify import (
        DEFAULT_CONF_THRESH, project_raw_layout_prediction, rectify_layout_page)

    try:
        img = cv2.imdecode(np.fromfile(str(src), np.uint8), cv2.IMREAD_COLOR)
    except OSError:
        return None
    if img is None:
        return None
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    pil = Image.fromarray(rgb)
    model = _model(str(models.path(models.LAYOUT)))
    page = model.batch_predict_with_geometry([pil])[0]
    raw, boxes, fixed = page.raw_prediction, page.boxes, None
    if correct:
        params = page.warp_params
        if params is None or params[1] < DEFAULT_CONF_THRESH:
            fixed = deskew_file(src, dst)  # モデルに自信が無いページは、行の濃淡から測る
            matrix = np.vstack([fixed.matrix, (0, 0, 1)]) if fixed else None
            size = _read_size(cv2, np, dst) if fixed else None
        else:
            done, _ = rectify_layout_page(pil, rgb, 1.0, params, raw["quads"], raw["labels"])
            matrix = done.matrix if done else None
            if done:
                cv2.imencode(".png", cv2.cvtColor(done.np_image, cv2.COLOR_RGB2BGR))[1].tofile(str(dst))
                size = done.np_image.shape[:2]
                fixed = Deskewed(dst, _tilt(matrix, *pil.size), matrix)
        if fixed:
            boxes = model.postprocess_prediction(project_raw_layout_prediction(raw, matrix), size)
    return PageLayout(fixed, [tuple(b["bbox"]) for b in boxes if b["label"] == "table"])


def _read_size(cv2, np, path: Path) -> Tuple[int, int]:
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_GRAYSCALE).shape[:2]
