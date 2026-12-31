"""追加モデル（MinerU 4.5 の ONNX モデル、Apache-2.0）の置き場所と取得

大きい（計 185MB）ので同封せず、`omni-markitdown --download-models` で1回だけ取る。
変換中に勝手に通信することはない。無ければ、モデルを使わない処理で続ける。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Callable, Dict, Tuple
from urllib.request import urlopen

REPO = "opendatalab/MinerU-4.5_models_onnx"
REVISION = "c1c1ce8617bb98df6bf67a2b3ee09bed8bfa16dc"

LAYOUT = "Layout/PP-DocLayoutV4/inference.onnx"
TABLE_SPLITTER = "Table/LynxTSR/eyes_splitter.onnx"
TABLE_HEAD = "Table/LynxTSR/head.onnx"

# 用途 → ファイル → (バイト数, SHA-256)
FILES: Dict[str, Dict[str, Tuple[int, str]]] = {
    "layout": {
        LAYOUT: (136832715, "47e158c877ba082674a00463e01a52aa84917f3ba5a2c77731688c85eb4b6e75"),
        "Layout/PP-DocLayoutV4/inference.yml":
            (1482, "12073ce49d0f7c96fc5ad5ebda2098267913b6b4a21fe453a9085765034ee408"),
    },
    "table": {
        TABLE_SPLITTER: (43789130, "49fce9ac7aed286352c6590e5e3fd954039b309ada764f92d6a0c49566402198"),
        TABLE_HEAD: (4194299, "f1e88cd6255c7083ce0a49fbd0210949686a0be921984e21e5507d9b114103bb"),
    },
}


def models_dir() -> Path:
    base = os.environ.get("OMNI_MODELS_DIR")
    root = Path(base) if base else Path.home() / ".cache" / "omni-markitdown" / "models"
    return root / REPO.split("/")[1]


def path(name: str) -> Path:
    return models_dir() / name


def _present(name: str, size: int) -> bool:
    p = path(name)
    return p.is_file() and p.stat().st_size == size


def ready(kind: str) -> bool:
    return all(_present(name, size) for name, (size, _) in FILES[kind].items())


def download(report: Callable[[str], None] = print) -> None:
    """足りないモデルだけを取り、ハッシュ値が合ったものだけを置く"""
    for files in FILES.values():
        for name, (size, sha) in files.items():
            if _present(name, size):
                continue
            report(f"{name}（{size / 1e6:.1f} MB）を取得しています…")
            dst = path(name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            part = dst.with_name(dst.name + ".part")
            digest = hashlib.sha256()
            try:
                with urlopen(f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}", timeout=60) as r, \
                        part.open("wb") as f:
                    while chunk := r.read(1 << 20):
                        digest.update(chunk)
                        f.write(chunk)
                if digest.hexdigest() != sha:
                    raise RuntimeError(f"{name} の中身が想定と違います（ハッシュ値が合わない）。取り直してください")
                part.replace(dst)
            finally:
                part.unlink(missing_ok=True)
    report(f"モデルの準備ができました: {models_dir()}")
