"""ページをまたぐ表・傾き補正・壊れた文字の修復・ページ範囲・ページの目印のテスト"""

import sys
from pathlib import Path

import pymupdf
import pytest

from omni_markitdown import cli, convert
from omni_markitdown.core.models import ConversionConfig
from omni_markitdown.engines import ocr_engine, pdf_engine
from omni_markitdown.engines.ocr_engine import TextBlock
from omni_markitdown.utils.page_range import parse_page_range
from omni_markitdown.utils.pdf_text import PLine
from omni_markitdown.utils.unicode_repair import repair_line

XS = (60, 200, 340, 520)


def _page(doc):
    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname="jp", fontbuffer=pymupdf.Font("japan").buffer)
    return page


def _text(page, x, y, s, size=10):
    page.insert_text((x, y), s, fontname="jp", fontsize=size)


def _table(page, top, rows, xs=XS, row_h=24):
    bottom = top + row_h * len(rows)
    for i in range(len(rows) + 1):
        page.draw_line((xs[0], top + i * row_h), (xs[-1], top + i * row_h))
    for x in xs:
        page.draw_line((x, top), (x, bottom))
    for i, r in enumerate(rows):
        for j, c in enumerate(r):
            _text(page, xs[j] + 5, top + i * row_h + 16, c)
    return bottom


def _save(doc, path):
    doc.save(str(path))
    doc.close()
    return path


def _n_tables(md):
    return md.count("| --- | --- | --- |")


HEAD = ["地点", "平日", "休日"]
ROWS_A = [HEAD] + [[f"甲{i}", f"{i}10", f"{i}20"] for i in range(1, 6)]
ROWS_B = [[f"乙{i}", f"{i}30", f"{i}40"] for i in range(1, 4)]


def _two_page_table(tmp_path, second, xs2=XS, top2=60, top1=640, before=None, after=None):
    doc = pymupdf.open()
    p1 = _page(doc)
    _text(p1, 60, 100, "観測の結果を次の表に示す。")
    _table(p1, top1, ROWS_A)
    if after:
        _text(p1, 60, 800 if top1 == 640 else 500, after)
    p2 = _page(doc)
    if before:
        _text(p2, 60, 50, before)
        top2 = 70
    end = _table(p2, top2, second, xs2)
    _text(p2, 60, end + 40, "以上が観測の結果である。")
    return convert(_save(doc, tmp_path / "t.pdf")).markdown


# ---------------------------------------------------------------- 表の結合

def test_table_continued_with_repeated_header_becomes_one_table(tmp_path):
    md = _two_page_table(tmp_path, [HEAD] + ROWS_B)
    assert _n_tables(md) == 1
    assert md.count("| 地点 | 平日 | 休日 |") == 1
    assert "| 甲5 | 510 | 520 |\n| 乙1 | 130 | 140 |" in md
    assert "以上が観測の結果である。" in md


def test_table_continued_without_header_keeps_first_row_as_data(tmp_path):
    md = _two_page_table(tmp_path, ROWS_B)
    assert _n_tables(md) == 1
    assert "| 甲5 | 510 | 520 |\n| 乙1 | 130 | 140 |" in md


def test_table_spanning_three_pages(tmp_path):
    doc = pymupdf.open()
    _table(_page(doc), 640, ROWS_A)
    _table(_page(doc), 60, [HEAD] + [[f"丙{i}", "1", "2"] for i in range(29)])
    _table(_page(doc), 60, [HEAD] + ROWS_B)
    md = convert(_save(doc, tmp_path / "t.pdf")).markdown
    assert _n_tables(md) == 1
    assert "| 丙28 | 1 | 2 |\n| 乙1 | 130 | 140 |" in md


def test_tables_with_different_columns_stay_apart(tmp_path):
    md = _two_page_table(tmp_path, ROWS_B, xs2=(60, 260, 400, 520))
    assert _n_tables(md) == 2


def test_tables_separated_by_text_stay_apart(tmp_path):
    assert _n_tables(_two_page_table(tmp_path, ROWS_B, before="次は別の年度の結果である。")) == 2


def test_table_ending_mid_page_is_not_continued(tmp_path):
    assert _n_tables(_two_page_table(tmp_path, ROWS_B, top1=200)) == 2


def test_note_on_continued_table_is_kept(tmp_path):
    doc = pymupdf.open()
    _table(_page(doc), 640, ROWS_A)
    p2 = _page(doc)
    _table(p2, 60, ROWS_B)
    p2.add_text_annot((300, 80), "この値を確認").update()
    md = convert(_save(doc, tmp_path / "t.pdf")).markdown
    assert _n_tables(md) == 1 and "この値を確認" in md


# ---------------------------------------------------------------- ページ範囲・目印

def test_parse_page_range():
    assert parse_page_range("1-3,5,8-", 9) == [0, 1, 2, 4, 7, 8]
    assert parse_page_range("２－３、5", 9) == [1, 2, 4]
    assert parse_page_range("3,1-3", 9) == [0, 1, 2]
    assert parse_page_range("8-20", 9) == [7, 8]
    for bad in ("0", "3-1", "abc", "10", "", "-"):
        with pytest.raises(ValueError):
            parse_page_range(bad, 9)


def _numbered_pdf(tmp_path, n=5):
    doc = pymupdf.open()
    for i in range(1, n + 1):
        p = _page(doc)
        _text(p, 60, 200, f"これは{'甲乙丙丁戊'[i - 1]}の章の本文である。")
        p.add_text_annot((300, 200), f"メモ{i}").update()
    return _save(doc, tmp_path / "n.pdf")


def test_pages_option_converts_only_those_and_keeps_original_numbers(tmp_path):
    r = convert(_numbered_pdf(tmp_path), pages="2,4-", page_markers=True)
    assert "甲の章" not in r.markdown and "丙の章" not in r.markdown
    assert [r.markdown.index(s) for s in ("<!-- p.2 -->", "乙の章", "<!-- p.4 -->", "丁の章", "<!-- p.5 -->", "戊の章")] == \
        sorted(r.markdown.index(s) for s in ("<!-- p.2 -->", "乙の章", "<!-- p.4 -->", "丁の章", "<!-- p.5 -->", "戊の章"))
    assert [n.page_number for n in r.notes] == [2, 4, 5]
    assert r.metadata["pages_count"] == 5
    assert r.metadata["converted_pages"] == [2, 4, 5]


def test_page_markers_are_off_by_default(tmp_path):
    assert "<!-- p." not in convert(_numbered_pdf(tmp_path)).markdown


def test_marker_only_page_does_not_absorb_next_page_text():
    out = pdf_engine._stitch_pages(["<!-- p.1 -->", "<!-- p.2 -->\n\n続きの文である。"])
    assert out == ["<!-- p.1 -->", "<!-- p.2 -->\n\n続きの文である。"]


def test_pages_on_non_pdf_warns(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("本文", encoding="utf-8")
    assert any("PDF" in w for w in convert(f, pages="1").metadata["warnings"])


def test_cli_pages(tmp_path, monkeypatch):
    out = tmp_path / "o.md"
    monkeypatch.setattr(sys, "argv", ["x", str(_numbered_pdf(tmp_path)), "-o", str(out), "--pages", "3", "--page-markers"])
    assert cli.main() == 0
    md = out.read_text(encoding="utf-8")
    assert "<!-- p.3 -->" in md and "丙の章" in md and "乙の章" not in md


# ---------------------------------------------------------------- 壊れた文字の修復

def _line(text, bbox=(100, 100, 300, 110)):
    return PLine(text, bbox, 10, spans=((text, 10, 0),))


def test_repair_line_fills_only_broken_characters():
    got = repair_line(_line("交通量の変化を観\ufffdした。"), [TextBlock("交通量の変花を観測した。", (200, 200, 600, 220))], 2)
    assert got.text == "交通量の変化を観測した。"  # OCR の読み違い（花）は持ち込まない
    assert got.spans[0][0] == got.text


def test_repair_line_ignores_unrelated_or_distant_ocr():
    line = _line("交通量の変化を観\ufffdした。")
    assert repair_line(line, [TextBlock("まったく別の文章がここにある", (200, 200, 600, 220))], 2) is line
    assert repair_line(line, [TextBlock("交通量の変化を観測した。", (200, 900, 600, 920))], 2) is line


def _broken_pdf(tmp_path):
    """「測」だけ文字コード表が壊れた PDF"""
    text = "交通量の変化を把握するために行った観測の結果をまとめた。"
    font = pymupdf.Font("japan")
    doc = pymupdf.open()
    _text(_page(doc), 100, 200, text)
    doc = pymupdf.open("pdf", doc.tobytes())
    rows = "".join(f"<{font.has_glyph(ord(c)):04x}> <{'fffd' if c == '測' else format(ord(c), '04x')}>\n" for c in sorted(set(text)))
    cmap = ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CMapName /X def\n/CMapType 2 def\n"
            f"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n{len(set(text))} beginbfchar\n{rows}endbfchar\n"
            "endcmap\nend\nend\n")
    for x in range(1, doc.xref_length()):
        kind, val = doc.xref_get_key(x, "ToUnicode")
        if kind == "xref":
            doc.update_stream(int(val.split()[0]), cmap.encode())
    return _save(doc, tmp_path / "b.pdf")


def test_broken_characters_are_repaired_with_ocr(tmp_path, monkeypatch):
    s = 200 / 72
    block = TextBlock("交通量の変化を把握するために行った観測の結果をまとめた。", (100 * s, 190 * s, 380 * s, 203 * s))
    monkeypatch.setattr(pdf_engine, "is_ocr_available", lambda c: True)
    monkeypatch.setattr(pdf_engine, "run_ndlocr", lambda imgs, c: {i: [block] for i in imgs})
    r = convert(_broken_pdf(tmp_path))
    assert "行った観測の結果" in r.markdown and "\ufffd" not in r.markdown
    assert r.metadata["repaired_text_pages"] == [1]
    assert any(d["kind"] == "文字化けを補正" for d in r.metadata["ocr_check"])


def test_unrepaired_broken_characters_are_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_engine, "is_ocr_available", lambda c: False)
    r = convert(_broken_pdf(tmp_path))
    assert "\ufffd" in r.markdown
    assert any("文字化け" in w and "p.1" in w for w in r.metadata["warnings"])


# ---------------------------------------------------------------- 傾き補正

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from omni_markitdown.utils import deskew  # noqa: E402


def _sheet(angle, vertical=False):
    """文字の代わりに小さな四角を並べたページを angle 度傾ける"""
    img = np.full((1400, 1000), 255, np.uint8)
    rng = np.random.default_rng(0)
    for y in range(150, 1250, 45):
        for x in range(120, 880, 26):
            if rng.random() < 0.85:
                cv2.rectangle(img, (x, y), (x + 18, y + 20), 0, 2)
    if vertical:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    h, w = img.shape
    return cv2.warpAffine(img, cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1), (w, h), borderValue=255)


@pytest.mark.parametrize("angle", [-8, -3, 0, 2, 5])
@pytest.mark.parametrize("vertical", [False, True])
def test_estimate_skew(angle, vertical):
    assert deskew.estimate_skew(_sheet(angle, vertical)) == pytest.approx(angle, abs=0.3)


def test_estimate_skew_returns_zero_without_text_lines():
    assert deskew.estimate_skew(np.full((500, 400), 255, np.uint8)) == 0
    photo = cv2.GaussianBlur(np.random.default_rng(1).integers(0, 255, (900, 700), np.uint8), (0, 0), 15)
    assert deskew.estimate_skew(cv2.normalize(photo, None, 0, 255, cv2.NORM_MINMAX)) == 0


def _write(path, img):
    cv2.imencode(".png", img)[1].tofile(str(path))
    return path


def test_deskew_file_straightens_and_moves_text_layer(tmp_path):
    from omni_markitdown.utils.ocr_textlayer import LayerLine
    src = _write(tmp_path / "日本語.png", _sheet(5))
    res = deskew.deskew_file(src, tmp_path / "out.png")
    assert res is not None and res.angle == pytest.approx(5, abs=0.3)
    out = cv2.imdecode(np.fromfile(str(res.path), np.uint8), 0)
    assert abs(deskew.estimate_skew(out)) < 0.3
    # 画像の中心にある行は、広げた画像でも中心に来る
    moved = res.move_lines([LayerLine("a", (400, 690, 600, 710))])[0]
    assert (moved.bbox[0] + moved.bbox[2]) / 2 == pytest.approx(out.shape[1] / 2, abs=2)
    assert (moved.bbox[1] + moved.bbox[3]) / 2 == pytest.approx(out.shape[0] / 2, abs=2)


def test_deskew_file_leaves_straight_page_alone(tmp_path):
    assert deskew.deskew_file(_write(tmp_path / "a.png", _sheet(0.5)), tmp_path / "out.png") is None


@pytest.mark.parametrize("enabled", [True, False])
def test_ocr_reads_straightened_image(tmp_path, monkeypatch, enabled):
    src = _write(tmp_path / "a.png", _sheet(5))
    seen = []

    def fake(images, config, timeout=None):
        seen.extend(deskew.estimate_skew(cv2.imdecode(np.fromfile(str(p), np.uint8), 0)) for p in images)
        return {p: "" for p in images}
    monkeypatch.setattr(ocr_engine, "run_ndlocr_xml", fake)
    r = ocr_engine.ocr_pages([src], ConversionConfig(ocr_deskew=enabled))
    assert (abs(seen[0]) < 0.3) is enabled
    assert (r[0].deskew_angle != 0) is enabled


def test_image_file_is_straightened_and_reported(tmp_path, monkeypatch):
    src = _write(tmp_path / "a.png", _sheet(5))
    monkeypatch.setattr(ocr_engine, "is_ocr_available", lambda c: True)
    monkeypatch.setattr(ocr_engine, "run_ndlocr_xml", lambda images, c, timeout=None: {p: "" for p in images})
    assert convert(src).metadata["deskew_angle"] == pytest.approx(5, abs=0.3)
