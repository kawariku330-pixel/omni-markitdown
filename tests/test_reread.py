"""読み飛ばした行を見つけて読み直す処理のテスト"""

import numpy as np
import pytest

from omni_markitdown.core.models import ConversionConfig
from omni_markitdown.engines.ocr_engine import TextBlock, process_page
from omni_markitdown.utils import line_reader, reread

cv2 = pytest.importorskip("cv2")

FULL = "新しい橋の完成により、対岸までの移動時間は半分になった。通勤だけでなく、"
SKIPPED = "新しい橋の完成により、通勤だけでなく、"
OTHER = "気温の上昇は農作物の生育にも影響を与える。山間部では田植えの時期を早めた"


def _blocks(text=SKIPPED, vertical=False):
    def box(i):
        a, b = (100, 100 + 40 * len(FULL)), (100 + 80 * i, 140 + 80 * i)
        return (b[0], a[0], b[1], a[1]) if vertical else (a[0], b[0], a[1], b[1])
    return [TextBlock(t, box(i), is_vertical=vertical, order=i) for i, t in enumerate([OTHER, text, OTHER, OTHER, OTHER])]


IMG = np.full((1800, 1800, 3), 255, np.uint8)


def _reader(monkeypatch, whole, pieces):
    """whole: 行全体を読んだ結果。pieces: 分けて読んだときの、つないだ結果"""
    calls = []

    def read(crop, chars=None):
        calls.append(crop.shape)
        if crop.shape[1] >= 40 * len(FULL):
            return whole
        first = sum(1 for s in calls if s[1] < 40 * len(FULL)) % 2 == 1
        return pieces[:len(pieces) // 2] if first else pieces[len(pieces) // 2:]
    monkeypatch.setattr(line_reader, "ready", lambda: True)
    monkeypatch.setattr(line_reader, "read_line", read)
    return calls


@pytest.mark.parametrize("vertical", [False, True])
def test_skipped_text_is_filled_when_readings_agree(monkeypatch, vertical):
    _reader(monkeypatch, FULL, FULL)
    blocks = _blocks(vertical=vertical)
    filled, doubtful = reread.fill_skipped(blocks, IMG)
    assert blocks[1].text == FULL and [b.text for b in filled] == [FULL] and not doubtful


def test_line_is_kept_and_reported_when_readings_disagree(monkeypatch):
    _reader(monkeypatch, "新しい橋の完成により、まったく別の文が長く続いている。通勤だけでなく、", FULL)
    blocks = _blocks()
    filled, doubtful = reread.fill_skipped(blocks, IMG)
    assert blocks[1].text == SKIPPED and not filled and doubtful == [blocks[1]]


def test_rereading_that_drops_original_text_is_rejected(monkeypatch):
    other = "これは元の行とは何の関係もない別の長い文章であり、採用してはならないもの"
    _reader(monkeypatch, other, other)
    blocks = _blocks()
    reread.fill_skipped(blocks, IMG)
    assert blocks[1].text == SKIPPED


def test_widely_spaced_line_is_confirmed_silently(monkeypatch):
    """字間が広いだけの行は、読み直しても同じなので、直しも警告もしない"""
    _reader(monkeypatch, SKIPPED, SKIPPED)
    blocks = _blocks()
    assert reread.fill_skipped(blocks, IMG) == ([], []) and blocks[1].text == SKIPPED


def test_normal_lines_are_not_reread(monkeypatch):
    calls = _reader(monkeypatch, FULL, FULL)
    assert reread.fill_skipped(_blocks(OTHER), IMG) == ([], []) and not calls


@pytest.mark.parametrize("enabled", [True, False])
def test_page_reports_filled_text(tmp_path, monkeypatch, enabled):
    _reader(monkeypatch, FULL, FULL)
    src = tmp_path / "a.png"
    cv2.imencode(".png", IMG)[1].tofile(str(src))
    res = process_page(_blocks(), 1800, 1800, src, ConversionConfig(ocr_reread_skips=enabled))
    assert ("対岸までの移動時間" in res.markdown) is enabled
    assert any(i["kind"] == "読み飛ばしを補正" for i in res.issues) is enabled
