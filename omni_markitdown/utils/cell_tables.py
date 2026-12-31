"""罫線の無い表を、マスごとに読む

ndlocr-lite は、離れて並んだ文字を1行にまとめて読むので、罫線の無い表は文字まで崩れる
（「中央駅前 1,204 980」→「中央訴前1,204800」など）。MinerU から写した表の認識（LynxTSR）で行と列を
見つけ、マスの中の文字の行を切り出し、同封の ndlocr-lite の文字認識（PARSeq）で読み直す。
"""

from __future__ import annotations

from functools import lru_cache
from typing import List, Optional, Sequence

from omni_markitdown.utils import line_reader, models
from omni_markitdown.utils.ocr_vision import _cv


def ready() -> bool:
    return models.ready("table") and line_reader.ready()


@lru_cache(maxsize=1)
def _structure(splitter: str, head: str):
    from omni_markitdown._vendor.mineru.lynxtsr.main import LynxTSR

    return LynxTSR(splitter, head)


def read_table(image, bbox: Sequence[float], text_height: Optional[float] = None) -> Optional[List[List[str]]]:
    """image（BGR）の bbox にある表を、行ごとのマスの文字にする。結合したマスは左上に文字を入れ、残りは空"""
    cv2, _ = _cv()
    if not ready():
        return None
    from omni_markitdown._vendor.mineru.cell_ocr import text_lines
    from omni_markitdown._vendor.mineru.lynxtsr.grid import order_text

    x0, y0, x1, y1 = (max(0, int(v)) for v in bbox)
    crop = image[y0:y1, x0:x1]
    if min(crop.shape[:2]) < 8:
        return None
    tsr = _structure(str(models.path(models.TABLE_SPLITTER)), str(models.path(models.TABLE_HEAD)))
    table = tsr.detect(crop[:, :, ::-1], [], frozenset())
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    rows = [[""] * (len(table.cols) - 1) for _ in table.rows[:-1]]
    for cell in table.cells:
        spans = [{"bbox": (a, b, c, d), "text": line_reader.read_line(crop[b:d, a:c])}
                 for a, b, c, d in text_lines(gray, cell["bbox"], text_height)]
        rows[cell["row_nums"].start][cell["column_nums"].start] = order_text([s for s in spans if s["text"]])
    return rows
