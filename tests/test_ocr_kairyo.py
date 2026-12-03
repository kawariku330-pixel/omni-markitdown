"""OCR の後処理（行の保持・チェック欄・FAX・読み違い・手直し表・文字層との照合・重複枠）のテスト"""

import json

import pytest

from omni_markitdown.core.models import ConversionConfig
from omni_markitdown.engines import ocr_engine
from omni_markitdown.engines.ocr_engine import TextBlock, blocks_to_markdown, process_page
from omni_markitdown.utils import ocr_post, ocr_textlayer, ocr_vision


def tb(text, x0, y0, x1, y1, **kw):
    return TextBlock(text=text, bbox=(x0, y0, x1, y1), **kw)


# --------------------------------------------------------------------------
# 行の保持
# --------------------------------------------------------------------------

def test_keep_lines_breaks_after_short_line_and_label():
    blocks = [
        tb("氏名　山田太郎", 100, 100, 400, 130, group=1),
        tb("住所　東京都千代田区一丁目一番地の", 100, 140, 900, 170, group=1),
        tb("一号", 100, 180, 160, 210, group=1),
        tb("1　請求の趣旨", 100, 220, 400, 250, group=1),
    ]
    md = blocks_to_markdown(blocks, keep_lines=True)
    lines = [l for l in md.splitlines() if l.strip()]
    assert any(l.startswith("氏名") for l in lines)
    assert any(l.startswith("住所") for l in lines)
    # 「1　請求の趣旨」は前の行につながらない
    assert any(l.startswith("1") for l in lines)


def test_label_detection():
    assert ocr_post.starts_with_label("(1) 総論", prev_ended=False)
    assert ocr_post.starts_with_label("第2　争点", prev_ended=False)
    assert not ocr_post.starts_with_label("ところで", prev_ended=True)


# --------------------------------------------------------------------------
# チェック欄
# --------------------------------------------------------------------------

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def _canvas():
    return np.zeros((200, 600), np.uint8)


def _box(img, x, y, s=26):
    cv2.rectangle(img, (x, y), (x + s, y + s), 255, 2)


def test_checkbox_checked_and_empty():
    img = _canvas()
    _box(img, 100, 80)               # 空
    _box(img, 300, 80)               # レ点あり
    cv2.line(img, (305, 95), (312, 103), 255, 3)
    cv2.line(img, (312, 103), (322, 85), 255, 3)
    boxes = ocr_vision.find_frame_boxes(img, 28)
    assert len(boxes) == 2
    # 「□ある□ない」: 1文字 = 50px として、□ が x=100 と x=300 に来るように並べる
    res = ocr_vision.resolve_checkboxes("□ある□ない", (100, 78, 400, 108), False, boxes, 28)
    assert res.text == "☐ある☑ない"


def test_checkbox_ignores_kanji_words():
    for text in ("今回の件", "口座番号", "ご回答ください", "進行を図るため"):
        res = ocr_vision.resolve_checkboxes(text, (0, 0, 200, 28), False, [], 28)
        assert res.text == text


def test_checkbox_without_frame_uses_glyph():
    res = ocr_vision.resolve_checkboxes("□あり", (0, 0, 90, 28), False, [], 28)
    assert res.text == "☐あり"


def test_nested_square_is_not_checkbox():
    img = _canvas()
    _box(img, 100, 80)
    cv2.rectangle(img, (108, 88), (118, 98), 255, 2)  # 「回」の内側の四角
    boxes = ocr_vision.find_frame_boxes(img, 28)
    assert boxes and boxes[0].nested


# --------------------------------------------------------------------------
# FAX・矢印
# --------------------------------------------------------------------------

def test_fax_header_is_moved_out():
    blocks = [
        tb("2026/12/01 10:15 FAX 03-1234-5678 P.001/003", 50, 10, 1100, 40),
        tb("回答書", 500, 200, 650, 240),
    ]
    hits = ocr_post.find_fax_lines(blocks, 1700)
    assert hits == [0]
    line = ocr_post.fax_record_line([blocks[0].text])
    assert line.startswith("> 📠 FAX の送受信記録")


def test_down_arrow_requires_tall_thin_frame():
    assert ocr_post.looks_down_arrow("|", (100, 100, 120, 160), 30)
    assert not ocr_post.looks_down_arrow("|", (100, 100, 120, 135), 30)
    assert not ocr_post.looks_down_arrow("本文", (100, 100, 120, 160), 30)


# --------------------------------------------------------------------------
# 読み違い・手直し表
# --------------------------------------------------------------------------

def test_common_misreads():
    assert ocr_post.apply_misreads("時効により消減する", ocr_post.COMMON_MISREADS) == "時効により消滅する"
    assert ocr_post.apply_misreads("共犯者の自由の信用性", ocr_post.COMMON_MISREADS) == "共犯者の自白の信用性"
    # 「自由な」はそのまま
    assert ocr_post.apply_misreads("本人の自由な意思", ocr_post.COMMON_MISREADS) == "本人の自由な意思"


def test_user_misreads_tsv(tmp_path):
    p = tmp_path / "m.tsv"
    p.write_text("# 注釈\n甲野太郎\t甲野太朗\nre:第(\\d)準備\t第\\1準備書面\n", encoding="utf-8")
    rules = ocr_post.load_misreads(str(p))
    assert ocr_post.apply_misreads("甲野太郎の第2準備", rules) == "甲野太朗の第2準備書面"


def test_line_end_period():
    assert ocr_post.fix_line_end_period("前提に.", "，") == "前提に，"
    assert ocr_post.fix_line_end_period("A.", "，") == "A."


def test_manual_fixes(tmp_path):
    p = tmp_path / "fixes.json"
    p.write_text(json.dumps([
        {"old": "誤記", "new": "正記"},
        {"start": "【", "end": "】", "new": "（差替）"},
        {"old": "無い文字列", "new": "x"},
    ], ensure_ascii=False), encoding="utf-8")
    md, missed = ocr_post.apply_manual_fixes("誤記です【ここは消える】終わり", str(p))
    assert md == "正記です（差替）終わり"
    assert len(missed) == 1


# --------------------------------------------------------------------------
# 要確認の一覧
# --------------------------------------------------------------------------

def test_text_issues_long_heading_and_date():
    md = "# これは本文がつながってしまった長すぎる見出しの例であり読みにくいものです。\n\n最判平5.13.2を参照"
    kinds = {i["kind"] for i in ocr_post.text_issues(md, 1)}
    assert "長い見出し" in kinds
    assert "崩れた日付" in kinds


# --------------------------------------------------------------------------
# 文字層との照合・重複枠
# --------------------------------------------------------------------------

def test_splice_skipped_middle():
    ocr = "本件契約は解除する"
    layer = "本件契約は令和5年4月1日をもって解除する"
    assert ocr_textlayer.splice_skipped(ocr, layer) == layer


def test_splice_ignores_unrelated_layer():
    assert ocr_textlayer.splice_skipped("本件契約は解除する", "ABCDEFGHIJKLMNOPQRSTU") == "本件契約は解除する"


def test_restore_label_prefix():
    assert ocr_textlayer.restore_label_prefix("請求の原因について述べる", "(ア) 請求の原因について述べる") \
        == "(ア)請求の原因について述べる"


def test_drop_contained_duplicates():
    blocks = [tb("氏名(名称) 株式会社 Bellega 様", 100, 100, 800, 130), tb("Bellega", 500, 102, 640, 128)]
    out = ocr_post.drop_contained_duplicates(blocks)
    assert [b.text for b in out] == ["氏名(名称) 株式会社 Bellega 様"]


def test_process_page_without_image():
    cfg = ConversionConfig()
    blocks = [tb("1　はじめに", 100, 100, 400, 130, group=1), tb("本文です。", 100, 140, 400, 170, group=1)]
    res = process_page(blocks, 1200, 1700, None, cfg)
    assert "はじめに" in res.markdown and "本文です。" in res.markdown


# --------------------------------------------------------------------------
# OCR 結果の保存（キャッシュ）
# --------------------------------------------------------------------------

def test_cache_key_depends_on_image_and_models(tmp_path):
    a = tmp_path / "a.png"
    b = tmp_path / "b.png"
    a.write_bytes(b"one")
    b.write_bytes(b"two")
    cmd = ["ndlocr-lite", "--det-weights", "deim.onnx"]
    assert ocr_engine._cache_key(a, cmd) == ocr_engine._cache_key(a, cmd)
    assert ocr_engine._cache_key(a, cmd) != ocr_engine._cache_key(b, cmd)
    assert ocr_engine._cache_key(a, cmd) != ocr_engine._cache_key(a, cmd[:-1] + ["other.onnx"])


def test_cache_can_be_disabled(tmp_path):
    assert ocr_engine._cache_dir(ConversionConfig(ocr_cache=False)) is None
    assert ocr_engine._cache_dir(ConversionConfig(ocr_cache_dir=str(tmp_path / "c"))) == tmp_path / "c"
