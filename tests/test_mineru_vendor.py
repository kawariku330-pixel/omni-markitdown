"""MinerU から写したコード（ゆがみ補正・罫線の無い表）とモデルの取得のテスト"""

import hashlib
import io
from pathlib import Path

import pymupdf
import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from omni_markitdown import cli
from omni_markitdown.core.models import ConversionConfig
from omni_markitdown.engines import ocr_engine
from omni_markitdown.engines.ocr_engine import TextBlock, process_page
from omni_markitdown.utils import cell_tables, deskew, models, page_layout
from omni_markitdown.utils.ocr_textlayer import LayerLine

ROOT = Path(__file__).resolve().parents[1]
BODY = "図書館の利用者数は三年続けて増えた。特に平日の午後に高校生の来館が目立ち、閲覧席が足りない日もあった。"
ROWS = [["地点", "平日の台数", "休日の台数"], ["中央駅前", "1,204", "980"],
        ["市役所通り", "856", "412"], ["南公園", "310", "675"]]


def _render(html):
    page = pymupdf.open().new_page()
    page.insert_htmlbox(pymupdf.Rect(60, 60, 535, 780), html)
    pm = page.get_pixmap(dpi=200)
    return np.frombuffer(pm.samples, np.uint8).reshape(pm.h, pm.w, pm.n)[:, :, :3].copy()


def _write(path, img):
    cv2.imencode(".png", img)[1].tofile(str(path))
    return path


def _read(path):
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)


def _text_page():
    return _render(f"<p style='font-size:12pt;line-height:1.8'>{BODY}</p>" * 6)


def _table_page():
    rows = "".join("<tr>" + "".join(f"<td style='padding:4px'>{c}</td>" for c in r) + "</tr>" for r in ROWS)
    return _render(f"<p>{BODY}</p><table style='width:100%'>{rows}</table><p>{BODY}</p>")


# ---------------------------------------------------------------- モデルの取得

@pytest.fixture
def tiny_models(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNI_MODELS_DIR", str(tmp_path / "m"))
    data = b"model"
    monkeypatch.setattr(models, "FILES", {"layout": {"a/x.onnx": (len(data), hashlib.sha256(data).hexdigest())}})
    calls = []

    def serve(body):
        def urlopen(url, timeout=None):
            calls.append(url)
            return io.BytesIO(body)
        monkeypatch.setattr(models, "urlopen", urlopen)
    return serve, calls


def test_download_models_once(tiny_models):
    serve, calls = tiny_models
    serve(b"model")
    assert not models.ready("layout")
    models.download()
    assert models.ready("layout") and models.path("a/x.onnx").read_bytes() == b"model"
    models.download()
    assert len(calls) == 1


def test_download_rejects_wrong_content(tiny_models):
    serve, _ = tiny_models
    serve(b"other")
    with pytest.raises(RuntimeError):
        models.download()
    assert not models.ready("layout")
    assert not list(models.models_dir().rglob("*.part"))


def test_cli_download_models(monkeypatch, capsys):
    monkeypatch.setattr(models, "download", lambda report=print: report("done"))
    monkeypatch.setattr("sys.argv", ["omni-markitdown", "--download-models"])
    assert cli.main() in (None, 0)
    assert "done" in capsys.readouterr().out


# ---------------------------------------------------------------- ゆがみ補正

def test_without_models_falls_back_to_own_deskew(tmp_path):
    assert page_layout.analyze(_write(tmp_path / "a.png", _text_page()), tmp_path / "o.png") is None


@pytest.mark.parametrize("turns", [1, 2, 3])
def test_move_lines_follows_quarter_turns(turns):
    """横倒しのスキャンの文字層も、起こした画像の同じ場所へ移る"""
    from omni_markitdown._vendor.mineru.rectify import quarter_turn_matrix
    h, w = 1400, 1000
    upright = np.full((h, w), 255, np.uint8)
    upright[300:330, 200:600] = 0
    turned = np.rot90(upright, turns)
    ys, xs = np.nonzero(turned == 0)
    line = LayerLine("a", (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    m = quarter_turn_matrix(turned.shape, -turns)
    assert deskew.Deskewed(Path("x"), 0, m).move_lines([line])[0].bbox == pytest.approx((200, 300, 600, 330), abs=1)


def _keystone(im, f=0.12):
    h, w = im.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[w * f, h * f * .5], [w * (1 - f), 0], [w, h], [0, h * (1 - f * .3)]])
    return cv2.warpPerspective(im, cv2.getPerspectiveTransform(src, dst), (w, h), borderValue=(255,) * 3)


@pytest.mark.parametrize("turns", [1, 2, 3])
def test_turned_page_is_set_upright(tmp_path, real_models, turns):
    page = _text_page()
    got = page_layout.analyze(_write(tmp_path / "a.png", np.rot90(page, turns)), tmp_path / "o.png")
    assert got.fixed is not None and np.array_equal(_read(got.fixed.path), page)


def test_tilt_is_corrected_and_reported(tmp_path, real_models):
    im = _text_page()
    h, w = im.shape[:2]
    im = cv2.warpAffine(im, cv2.getRotationMatrix2D((w / 2, h / 2), 5, 1), (w, h), borderValue=(255,) * 3)
    got = page_layout.analyze(_write(tmp_path / "a.png", im), tmp_path / "o.png")
    assert got.fixed.angle == pytest.approx(5, abs=0.5)
    assert abs(deskew.estimate_skew(cv2.cvtColor(_read(got.fixed.path), cv2.COLOR_BGR2GRAY))) <= 0.5


def test_keystone_is_corrected(tmp_path, real_models):
    got = page_layout.analyze(_write(tmp_path / "a.png", _keystone(_text_page())), tmp_path / "o.png")
    assert abs(got.fixed.matrix[2][0]) + abs(got.fixed.matrix[2][1]) > 1e-6  # 回転だけでなく遠近も直している


def test_straight_page_is_untouched_and_no_deskew_is_respected(tmp_path, real_models):
    assert page_layout.analyze(_write(tmp_path / "a.png", _text_page()), tmp_path / "o.png").fixed is None
    turned = _write(tmp_path / "b.png", np.rot90(_text_page(), 2))
    assert page_layout.analyze(turned, tmp_path / "o.png", correct=False).fixed is None


# ---------------------------------------------------------------- 罫線の無い表

def test_borderless_table_is_read_cell_by_cell(tmp_path, real_models):
    src = _write(tmp_path / "a.png", _table_page())
    got = page_layout.analyze(src, tmp_path / "o.png")
    assert len(got.tables) == 1
    assert cell_tables.read_table(_read(src), got.tables[0]) == ROWS


def test_tables_follow_the_straightened_page(tmp_path, real_models):
    src = _write(tmp_path / "a.png", np.rot90(_table_page(), 1))
    got = page_layout.analyze(src, tmp_path / "o.png")
    assert cell_tables.read_table(_read(got.fixed.path), got.tables[0]) == ROWS


def _blocks(mid="中央駅前1,204980市役所通り856412南公園310675"):
    return [TextBlock("前の文である。", (100, 100, 500, 130), order=0),
            TextBlock(mid, (100, 200, 900, 230), order=1),
            TextBlock("後の文である。", (100, 400, 500, 430), order=2)]


def _process(tmp_path, monkeypatch, blocks, rows, **kw):
    monkeypatch.setattr(cell_tables, "read_table", lambda image, bbox, text_height=None: rows)
    src = _write(tmp_path / "a.png", np.full((1000, 1000, 3), 255, np.uint8))
    return process_page(blocks, 1000, 1000, src, ConversionConfig(**kw), layout_tables=[(90, 190, 910, 300)]).markdown


def test_table_replaces_garbled_lines_in_place(tmp_path, monkeypatch):
    md = _process(tmp_path, monkeypatch, _blocks(), ROWS)
    assert "| 地点 | 平日の台数 | 休日の台数 |" in md and "1,204980" not in md
    assert md.index("前の文") < md.index("| 地点") < md.index("後の文")


@pytest.mark.parametrize("rows", [None, [["一つの列だけ"], ["の表"]], [["短", "い"], ["", ""]]])
def test_lines_are_kept_when_table_is_doubtful(tmp_path, monkeypatch, rows):
    """表にならない、または読めた文字が元より大幅に少ないときは、元の行を残す"""
    md = _process(tmp_path, monkeypatch, _blocks(), rows)
    assert "1,204980" in md and "| --- |" not in md


def test_checkbox_lines_are_not_replaced(tmp_path, monkeypatch):
    md = _process(tmp_path, monkeypatch, _blocks("☑ある　☐ない"), ROWS)
    assert "☑ある" in md and "| 地点" not in md


def test_no_tables_option(tmp_path, monkeypatch):
    assert "| 地点" not in _process(tmp_path, monkeypatch, _blocks(), ROWS, ocr_tables=False)


def test_ocr_pages_uses_layout_result(tmp_path, monkeypatch):
    src = _write(tmp_path / "a.png", _text_page())
    out = _write(tmp_path / "fixed.png", _text_page())
    fixed = deskew.Deskewed(out, 0.0, np.eye(3))
    monkeypatch.setattr(page_layout, "analyze", lambda s, d, correct=True: page_layout.PageLayout(fixed, []))
    seen = []
    monkeypatch.setattr(ocr_engine, "run_ndlocr_xml", lambda images, c, timeout=None: seen.extend(images) or {})
    res = ocr_engine.ocr_pages([src], ConversionConfig())[0]
    assert seen == [out] and res.straightened
    seen.clear()
    assert not ocr_engine.ocr_pages([src], ConversionConfig(ocr_layout_model=False))[0].straightened
    assert seen == [src]


# ---------------------------------------------------------------- ライセンス

def test_license_files_are_shipped():
    vendor = ROOT / "omni_markitdown/_vendor/mineru"
    listed = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for name in ("LICENSE.md", "NOTICE.md", "lynxtsr/LICENSE", "lynxtsr/NOTICE"):
        assert (vendor / name).stat().st_size > 0
        assert f"omni_markitdown/_vendor/mineru/{name}" in listed
    for f in vendor.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert not text or f.name == "_compat.py" or "Modified for omni-markitdown from MinerU" in text
