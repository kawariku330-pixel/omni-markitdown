"""同封の ndlocr-lite の文字認識（PARSeq）で、切り出した1行の画像を読む"""

from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path
from typing import Optional

from omni_markitdown.utils.ocr_vision import _cv

_NDL = Path(__file__).resolve().parents[1] / "_vendor" / "ndlocr_lite"


def ready() -> bool:
    return (_cv()[0] is not None and (_NDL / "parseq.py").is_file()
            and all(importlib.util.find_spec(m) for m in ("onnxruntime", "yaml")))


@lru_cache(maxsize=1)
def _parseq():
    # ndlocr-lite のモジュール名は一般的なので、sys.modules に載せずにファイルから読み込む
    import yaml

    spec = importlib.util.spec_from_file_location("_omni_ndl_parseq", _NDL / "parseq.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = yaml.safe_load((_NDL / "config" / "NDLmoji.yaml").read_text(encoding="utf-8"))
    return module.PARSEQ, list(config["model"]["charset_train"])


@lru_cache(maxsize=3)
def _recognizer(chars: int):
    cls, charset = _parseq()
    return cls(str(next((_NDL / "model").glob(f"parseq-*-{chars}-tiny-*.onnx"))), charset)


def read_line(crop, chars: Optional[int] = None) -> str:
    """横長の1行の画像（BGR）を読む。chars: 使うモデル（30・50・100字用）。省くと幅から選ぶ"""
    cv2, _ = _cv()
    h, w = crop.shape[:2]
    if w < h * 1.4:  # 縦長の画像は縦書きとして回されるので、1文字だけの画像は余白を足す
        side = int(h * 1.4) - w
        crop = cv2.copyMakeBorder(crop, 0, 0, side // 2, side - side // 2, cv2.BORDER_REPLICATE)
    ratio = w / h
    return _recognizer(chars or (30 if ratio < 20 else 50 if ratio < 36 else 100)).read(crop).strip()
