"""OcrEngine: ndlocr-lite (国立国会図書館) による日本語文献・縦書き・多段組OCR

ndlocr-lite の読み取り部分とモデルを omni_markitdown/_vendor/ndlocr_lite に同封している
（CC BY 4.0。ライセンスは同フォルダの LICENCE / LICENCE_DEPENDENCIES / NOTICE.md）。

    pip install -e ".[ocr]"   # 同封版が使う部品（opencv など）を入れる

同封版は外部プロセス（本体と同じ Python）で動かす。ndlocr-lite のモジュール名（ocr, config, model）が
一般的なので、本体のプロセスに読み込むと名前がぶつかるため。部品が無いときは、別に入れた
`ndlocr-lite` コマンド（uv tool install git+https://github.com/ndl-lab/ndlocr-lite）も使える。

出力XMLの LINE 要素（STRING / TYPE / ORDER / X / Y / WIDTH / HEIGHT）を読み、
ORDER（ndlocr-lite の XY-cut による読み順）に並べて Markdown にする。

読み取ったあとの整え方（ocr_pages）:
- FAX の送受信記録の行を本文から外し、ページの頭に1行でまとめる
- 細長い枠の記号のかけらを「↓」に戻す
- 途中を読み飛ばした疑いのある行を、分割するなどして読み直す（reread）
- 文字層（スキャナ・スマホの見えない文字）があれば、読み飛ばし・読み落としを補う
- チェック欄（□・口・図・凹 など）を画像で確かめて ☑／☐ にする
- 罫線の表を画像から見つけ、表の中の行を Markdown の表に組む
- ブロックの中の行を上から順に並べ、箇条・ラベル・右端まで届かない行で改行を残す
- よくある読み違いを直し、要確認の候補（読み飛ばしの疑いなど）を照合リストに出す
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from omni_markitdown.core.models import ConversionConfig, ConversionResult
from omni_markitdown.engines.base import BaseEngine
from omni_markitdown.utils import cell_tables, ocr_post, page_layout, reread
from omni_markitdown.utils.deskew import Deskewed, deskew_file
from omni_markitdown.utils.file_guard import verify_file_readable
from omni_markitdown.utils.ocr_check import extract_check_items
from omni_markitdown.utils.pdf_text import ends_sentence, merge_broken_paragraphs, normalize_ocr_punctuation
from omni_markitdown.utils.reading_order import xy_cut_order

INSTALL_HINT = (
    "OCRエンジン（ndlocr-lite）が使えません。同封版を使うには "
    "pip install -e \".[ocr]\" で部品を入れてください"
    "（または uv tool install git+https://github.com/ndl-lab/ndlocr-lite / 環境変数 OMNI_NDLOCR_CMD）"
)

# 本文として出さない領域（柱=欄外の書名・章名、ノンブル=ページ番号、ルビ）
SKIP_TYPES = {"柱", "ノンブル", "ルビ", "block_pillar", "block_folio", "block_rubi"}
TITLE_TYPES = {"タイトル本文", "line_title", "title"}
# 「。」の直後の 1〜2桁の数字＋日本語（数字の後が年・条・円などの単位なら段落番号ではない）
SECTION_NUMBER_SPLIT_RE = re.compile(
    r"(?<=。)(?=[0-9０-９]{1,2}(?![0-9０-９年月日条項号巻頁人円万千百件回名歳時分秒％%・.．,，])[぀-ヿ㐀-鿿（(「])"
)


class OcrUnavailableError(RuntimeError):
    """OCRエンジンが使えないときのエラー"""


@dataclass
class TextBlock:
    """OCRで読み取った1行（または1ブロック）"""
    text: str
    bbox: Tuple[float, float, float, float]  # (x0, y0, x1, y1)
    is_vertical: bool = False
    confidence: float = 1.0
    kind: str = "body"  # body / title
    order: Optional[float] = None
    group: Optional[int] = None  # 同じ本文ブロックに属する行は同じ番号


@dataclass
class OcrPageResult:
    """1ページ（1画像）分の OCR の結果"""
    markdown: str
    issues: List[Dict] = field(default_factory=list)  # 照合リストに出す要確認の候補
    notes: List[str] = field(default_factory=list)    # 文字層から補った内容など
    straightened: bool = False                        # 傾き・ゆがみ・横倒しを直してから読んだか
    deskew_angle: float = 0.0                         # まっすぐにしたときの、元の傾き（度）
    lines_count: int = 0                              # 読み取った行の数
    vertical: bool = False                            # 縦書きの行が半分を超える


def sort_blocks_reading_order(blocks: List[TextBlock], is_vertical: Optional[bool] = None) -> List[TextBlock]:
    """ブロックを読み順に並べる

    ndlocr-lite が読み順（ORDER）を付けていればそれに従う。
    無ければ XY-cut で段組・縦書きを考慮して並べる。
    is_vertical を省略すると、縦長の行が過半数かどうかで判定する。
    """
    if not blocks:
        return []
    if all(b.order is not None for b in blocks):
        return sorted(blocks, key=lambda b: b.order)
    if is_vertical is None:
        is_vertical = sum(1 for b in blocks if b.is_vertical) > len(blocks) / 2
    return xy_cut_order(blocks, lambda b: b.bbox, vertical=is_vertical)


# --------------------------------------------------------------------------
# ndlocr-lite の呼び出し
# --------------------------------------------------------------------------

BUNDLED_OCR_SCRIPT = Path(__file__).resolve().parent.parent / "_vendor" / "ndlocr_lite" / "ocr.py"
BUNDLED_MODEL_FILES = {
    "--det-weights": ("model", "deim-s-1024x1024.onnx"),
    "--det-classes": ("config", "ndl.yaml"),
    "--rec-weights30": ("model", "parseq-ndl-24x256-30-tiny-189epoch-tegaki3-r8data-202604.onnx"),
    "--rec-weights50": ("model", "parseq-ndl-24x384-50-tiny-300epoch-tegaki3-r8data-202604.onnx"),
    "--rec-weights": ("model", "parseq-ndl-24x768-100-tiny-153epoch-tegaki3-r8data-202604.onnx"),
    "--rec-classes": ("config", "NDLmoji.yaml"),
}
# Windows は長いパスの許可が無いと、260文字を超えるパスのファイルを開けない。
# モデル名が長いので、深いフォルダ（OneDrive の下など）に置くと超えやすい
WINDOWS_MAX_PATH = 259
# Windows のアプリ制御（スマート アプリ コントロールなど）で実行ファイルが止められたときのエラー番号
WINERROR_APP_CONTROL = 4551


def windows_long_path(path: Path) -> str:
    """Windows で 260 文字を超えるパスに \\\\?\\ を付けて、上限なしで開けるようにする"""
    s = str(path)
    if os.name == "nt" and len(s) > WINDOWS_MAX_PATH and not s.startswith("\\\\?\\"):
        if s.startswith("\\\\"):  # ネットワークドライブ \\server\share
            return "\\\\?\\UNC\\" + s[2:]
        return "\\\\?\\" + s
    return s


def bundled_model_args() -> List[str]:
    """同封のモデル・設定ファイルを、長いパス対策をしたうえで明示的に渡す"""
    base = BUNDLED_OCR_SCRIPT.parent
    args: List[str] = []
    for flag, parts in BUNDLED_MODEL_FILES.items():
        args += [flag, windows_long_path(base.joinpath(*parts))]
    return args
# 同封版の ndlocr-lite（画像の読み取り部分）が使う外部パッケージ
BUNDLED_OCR_MODULES = ("numpy", "onnxruntime", "cv2", "PIL", "yaml", "lxml", "tqdm", "networkx")


def bundled_ocr_ready() -> bool:
    """同封版を動かせるか（スクリプトと部品がそろっているか）"""
    if not BUNDLED_OCR_SCRIPT.exists():
        return False
    return all(importlib.util.find_spec(m) is not None for m in BUNDLED_OCR_MODULES)


def bundled_command() -> List[str]:
    return [sys.executable, str(BUNDLED_OCR_SCRIPT)] + bundled_model_args()


def find_ndlocr_command(config: Optional[ConversionConfig] = None) -> Optional[List[str]]:
    """ndlocr-lite の実行コマンドを探す。見つからなければ None

    優先順: 設定 ndlocr_command → 環境変数 OMNI_NDLOCR_CMD → 同封版 → PATH 上の ndlocr-lite
    """
    raw = (config.ndlocr_command if config else None) or os.environ.get("OMNI_NDLOCR_CMD")
    if raw:
        parts = shlex.split(raw, posix=(os.name != "nt"))
        # Windows では posix=False のため "..." の引用符が残るので外す
        return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
    # 同封版: `pip install omni-markitdown[ocr]` で部品がそろっていれば、本体と同じ Python で動かす
    if bundled_ocr_ready():
        return bundled_command()
    exe = shutil.which("ndlocr-lite")
    if exe:
        return [exe]
    return None


def is_ocr_available(config: Optional[ConversionConfig] = None) -> bool:
    return find_ndlocr_command(config) is not None


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (0x3040 <= cp <= 0x30FF or 0x3400 <= cp <= 0x9FFF
            or 0xF900 <= cp <= 0xFAFF or 0xFF00 <= cp <= 0xFFEF or 0x3000 <= cp <= 0x303F)


def _join_lines(lines: Sequence[str]) -> str:
    """同じ段落の行をつなぐ。日本語どうしは空白なし、英単語どうしは空白1つ"""
    out = ""
    for ln in (l.strip() for l in lines):
        if not ln:
            continue
        if out and not _is_cjk(out[-1]) and not _is_cjk(ln[0]) and out[-1].isalnum() and ln[0].isalnum():
            out += " "
        out += ln
    return out


def parse_ndlocr_xml(xml_text: str) -> List[TextBlock]:
    """ndlocr-lite の出力XMLから行を取り出す"""
    return parse_ndlocr_page(xml_text)[0]


def parse_ndlocr_page(xml_text: str) -> Tuple[List[TextBlock], float, float]:
    """ndlocr-lite の出力XMLから、行とページ（画像）の幅・高さを取り出す"""
    root = ET.fromstring(xml_text)
    page_el = root if root.tag == "PAGE" else root.find(".//PAGE")
    try:
        page_w = float(page_el.get("WIDTH")) if page_el is not None else 0.0
        page_h = float(page_el.get("HEIGHT")) if page_el is not None else 0.0
    except (TypeError, ValueError):
        page_w = page_h = 0.0
    parent: Dict[ET.Element, ET.Element] = {c: p for p in root.iter() for c in p}
    group_ids: Dict[int, int] = {}
    blocks: List[TextBlock] = []

    for line in root.iter("LINE"):
        text = (line.get("STRING") or "").strip()
        if not text:
            continue
        line_type = (line.get("TYPE") or "").strip()

        # 祖先のブロックの種類も見る（柱・ノンブルの中の行は捨てる）
        anc = parent.get(line)
        container = None
        skip = line_type in SKIP_TYPES
        while anc is not None and anc.tag not in ("PAGE", "OCRDATASET"):
            if (anc.get("TYPE") or "") in SKIP_TYPES:
                skip = True
            if container is None and anc.tag in ("TEXTBLOCK", "BLOCK"):
                container = anc
            anc = parent.get(anc)
        if skip:
            continue

        try:
            x, y = float(line.get("X")), float(line.get("Y"))
            w, h = float(line.get("WIDTH")), float(line.get("HEIGHT"))
        except (TypeError, ValueError):
            continue
        try:
            order = float(line.get("ORDER")) if line.get("ORDER") is not None else None
        except ValueError:
            order = None
        try:
            conf = float(line.get("CONF") or 1.0)
        except ValueError:
            conf = 1.0

        kind = "title" if (line_type in TITLE_TYPES or "タイトル" in line_type) else "body"
        group = group_ids.setdefault(id(container), len(group_ids)) if container is not None else None
        blocks.append(TextBlock(text=text, bbox=(x, y, x + w, y + h), is_vertical=h > w,
                                confidence=conf, kind=kind, order=order, group=group))
    return blocks, page_w, page_h


# --------------------------------------------------------------------------
# 行を段落にまとめる
# --------------------------------------------------------------------------

@dataclass
class _Row:
    """同じ高さに並ぶ行（書式では1行が左右に分かれて読まれることがある）をまとめたもの"""
    text: str
    bbox: Tuple[float, float, float, float]
    kind: str
    vertical: bool

    @property
    def size(self) -> float:  # 1文字の大きさ（横書きは行の高さ、縦書きは行の幅）
        x0, y0, x1, y1 = self.bbox
        return (x1 - x0) if self.vertical else (y1 - y0)


def _has_side_by_side_columns(lines: Sequence[TextBlock]) -> bool:
    """ブロックの中に、左右に並ぶ長い行（2段組）が何組もあるか"""
    if len(lines) < 6:
        return False
    left = min(b.bbox[0] for b in lines)
    right = max(b.bbox[2] for b in lines)
    width = max(1.0, right - left)
    pairs = 0
    for i, a in enumerate(lines):
        for b in lines[i + 1:]:
            if (a.bbox[2] - a.bbox[0]) > width * 0.3 and (b.bbox[2] - b.bbox[0]) > width * 0.3:
                ov = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
                if ov > 0.5 * min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1]) and \
                        (a.bbox[2] <= b.bbox[0] or b.bbox[2] <= a.bbox[0]):
                    pairs += 1
    return pairs >= 3


def _rows_of(lines: Sequence[TextBlock]) -> List[_Row]:
    """ブロックの中の行を、読む順の「行」にする。

    横書き: 上から下へ並べ直し、同じ高さに分かれて読まれた行は左から右へ1行にまとめる
    （ndlocr-lite の ORDER はブロックの中で前後することがある）。2段組らしいときは ORDER のまま。
    縦書き: ORDER のまま"""
    if not lines:
        return []
    vertical = sum(1 for b in lines if b.is_vertical) > len(lines) / 2
    if vertical or _has_side_by_side_columns(lines):
        return [_Row(b.text, b.bbox, b.kind, b.is_vertical) for b in lines]
    ordered = sorted(lines, key=lambda b: ((b.bbox[1] + b.bbox[3]) / 2, b.bbox[0]))
    groups: List[List[TextBlock]] = []
    for b in ordered:
        cy = (b.bbox[1] + b.bbox[3]) / 2
        h = b.bbox[3] - b.bbox[1]
        if groups:
            last = groups[-1]
            lcy = statistics.mean((o.bbox[1] + o.bbox[3]) / 2 for o in last)
            lh = min(o.bbox[3] - o.bbox[1] for o in last)
            if abs(cy - lcy) <= 0.5 * min(h, lh):
                last.append(b)
                continue
        groups.append([b])
    rows: List[_Row] = []
    for g in groups:
        g.sort(key=lambda b: b.bbox[0])
        text = ""
        for i, b in enumerate(g):
            if i:
                gap = b.bbox[0] - g[i - 1].bbox[2]
                if gap > (b.bbox[3] - b.bbox[1]) * 1.0:
                    text += "　"
            text += b.text
        bbox = (min(b.bbox[0] for b in g), min(b.bbox[1] for b in g),
                max(b.bbox[2] for b in g), max(b.bbox[3] for b in g))
        kind = "title" if all(b.kind == "title" for b in g) else "body"
        rows.append(_Row(text, bbox, kind, False))
    return rows


@dataclass
class _Para:
    text: str
    kind: str
    group_start: bool     # ブロックの最初の段落か
    can_continue: bool    # 最後の行が右端（縦書きは下端）まで届いている＝次のブロックへ文が続きうる


def _split_rows(rows: Sequence[_Row], keep_lines: bool) -> List[_Para]:
    """1つのブロックの行を段落に分ける"""
    if not rows:
        return []
    vertical = rows[0].vertical
    lead = min(r.bbox[1] if vertical else r.bbox[0] for r in rows)
    tail = max(r.bbox[3] if vertical else r.bbox[2] for r in rows)
    size = statistics.median(r.size for r in rows) or 1.0

    def short(r: _Row) -> bool:
        end = r.bbox[3] if vertical else r.bbox[2]
        return len(rows) > 1 and end < tail - 2 * size

    def indented(r: _Row) -> bool:
        start = r.bbox[1] if vertical else r.bbox[0]
        return start > lead + 0.6 * size

    paras: List[_Para] = []
    cur: List[_Row] = []

    def flush():
        if cur:
            text = _join_lines([r.text for r in cur])
            if text:
                last = cur[-1]
                paras.append(_Para(text, cur[0].kind, not paras, not short(last)))
        cur.clear()

    for r in rows:
        if cur:
            prev = cur[-1]
            brk = r.kind != prev.kind
            if keep_lines and not brk:
                prev_ended = bool(ocr_post.SENTENCE_END_RE.search(prev.text))
                brk = (short(prev)
                       or ocr_post.starts_with_label(r.text, prev_ended or short(prev))
                       or (prev_ended and indented(r)))
            if brk:
                flush()
        cur.append(r)
    flush()
    return paras


def blocks_to_markdown(blocks: List[TextBlock], keep_lines: bool = True,
                       tables: Optional[List[Tuple[int, str]]] = None) -> str:
    """読み順に並んだ行を、見出しと段落にまとめて Markdown にする

    keep_lines: ブロックの中でも、箇条・ラベル・右端まで届かない行・字下げで改行を残す。
                False なら従来どおり、ブロックの中の行をすべてつなぐ
    tables: (挿入位置＝blocks の何番目の行の前か, 表の Markdown) の一覧"""
    # ブロックごとに行を集める（ブロックの順は、そのブロックの最初の行の読み順）
    seq: List[Tuple[str, object]] = []
    groups: Dict[object, List[TextBlock]] = {}
    table_at: Dict[int, List[str]] = {}
    for pos, md in tables or []:
        table_at.setdefault(pos, []).append(md)
    for i, b in enumerate(blocks):
        for md in table_at.pop(i, []):
            seq.append(("table", md))
        key = ("g", b.group) if b.group is not None else ("solo", id(b))
        if b.kind == "title" and not keep_lines:
            key = ("title",) + key
        if key not in groups:
            groups[key] = []
            seq.append(("group", key))
        groups[key].append(b)
    for pos in sorted(table_at):
        seq.extend(("table", md) for md in table_at[pos])

    items: List[_Para] = []
    for kind, val in seq:
        if kind == "table":
            items.append(_Para(val, "table", True, False))
            continue
        lines = groups[val]
        if keep_lines:
            items.extend(_split_rows(_rows_of(lines), True))
        else:
            # 従来の動き: ブロックの中の行をすべてつなぐ（見出しの行は別の段落）
            text = _join_lines([b.text for b in lines])
            if text:
                items.append(_Para(text, lines[0].kind, True, True))

    paras: List[str] = []
    prev: Optional[_Para] = None
    for it in items:
        if it.kind == "table":
            paras.append(it.text)
            prev = it
            continue
        text = normalize_ocr_punctuation(it.text)
        rendered = f"## {text}" if it.kind == "title" else text
        # ブロック（段・ページの境目）をまたいで文が続いているときだけ前の段落につなぐ
        if (paras and prev is not None and it.group_start and prev.kind == "body" and it.kind == "body"
                and prev.can_continue
                and not ocr_post.starts_with_label(text, False)
                and merge_broken_paragraphs([paras[-1], text]) == [_join_lines([paras[-1], text])]):
            paras[-1] = _join_lines([paras[-1], text])
        else:
            paras.append(rendered)
        prev = it
    # 「…注目される。2今回の調査は」のように、文末の直後に段落番号が来たらそこで段落を分ける
    split: List[str] = []
    for p in paras:
        if p.startswith("|"):
            split.append(p)
        else:
            split.extend(x for x in SECTION_NUMBER_SPLIT_RE.split(p) if x)
    return "\n\n".join(split)


# --------------------------------------------------------------------------
# 実行とキャッシュ
# --------------------------------------------------------------------------

CACHE_VERSION = "1"


def _cache_dir(config: ConversionConfig) -> Optional[Path]:
    if not config.ocr_cache:
        return None
    base = Path(config.ocr_cache_dir) if config.ocr_cache_dir else Path.home() / ".cache" / "omni-markitdown" / "ocr"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return base


def _cache_key(img: Path, cmd: Sequence[str]) -> str:
    """画像の中身・OCR のコマンド（モデル名）で決まるキー。同じ PDF・同じ解像度なら同じ画像になる"""
    h = hashlib.sha256()
    h.update(CACHE_VERSION.encode())
    h.update("\0".join(Path(c).name for c in cmd).encode("utf-8"))
    h.update(img.read_bytes())
    return h.hexdigest()


def _run_command(cmd: List[str], src: Path, out: Path, timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd + ["--sourcedir", str(src), "--output", str(out)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except OSError as e:
        # 別に入れた ndlocr-lite.exe がアプリ制御で止められたら、同封版（本体と同じ Python）で動かす
        if getattr(e, "winerror", None) == WINERROR_APP_CONTROL and cmd[0] != sys.executable and bundled_ocr_ready():
            return _run_command(bundled_command(), src, out, timeout)
        raise


def run_ndlocr_xml(images: Sequence[Path], config: ConversionConfig, timeout: Optional[int] = None) -> Dict[Path, str]:
    """画像をまとめて ndlocr-lite にかけ、画像ごとの出力XMLを返す（モデルの読み込みは1回）。
    キャッシュにある画像は読み直さない"""
    cmd = find_ndlocr_command(config)
    if cmd is None:
        raise OcrUnavailableError(INSTALL_HINT)

    results: Dict[Path, str] = {}
    cache = _cache_dir(config)
    keys: Dict[Path, str] = {}
    todo: List[Path] = []
    for img in images:
        if cache is not None:
            keys[img] = _cache_key(img, cmd)
            hit = cache / f"{keys[img]}.xml"
            if hit.exists():
                results[img] = hit.read_text(encoding="utf-8")
                continue
        todo.append(img)
    if not todo:
        return results

    if timeout is None:
        timeout = 300 + 120 * len(todo)  # モデル読み込み + 1枚あたり最大2分
    with tempfile.TemporaryDirectory(prefix="omni_ocr_") as tmp:
        tmp_p = Path(tmp)
        src = tmp_p / "src"
        out = tmp_p / "out"
        src.mkdir()
        out.mkdir()
        # ファイル名の重複・全角文字を避けるため、連番の名前でコピーしてから渡す
        names: Dict[str, Path] = {}
        for i, img in enumerate(todo):
            name = f"img{i:05d}{img.suffix.lower()}"
            shutil.copyfile(img, src / name)
            names[Path(name).stem] = img

        proc = _run_command(cmd, src, out, timeout)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-800:]
            raise RuntimeError(f"ndlocr-lite の実行に失敗しました (exit {proc.returncode}): {tail}")

        for stem, original in names.items():
            xml_p = out / f"{stem}.xml"
            xml = xml_p.read_text(encoding="utf-8") if xml_p.exists() else ""
            results[original] = xml
            if cache is not None and xml:
                try:
                    (cache / f"{keys[original]}.xml").write_text(xml, encoding="utf-8")
                except OSError:
                    pass
    return results


def run_ndlocr(images: Sequence[Path], config: ConversionConfig, timeout: Optional[int] = None) -> Dict[Path, List[TextBlock]]:
    """画像をまとめて ndlocr-lite にかけ、画像ごとの行リストを返す"""
    xmls = run_ndlocr_xml(images, config, timeout)
    return {img: (parse_ndlocr_xml(x) if x else []) for img, x in xmls.items()}


# --------------------------------------------------------------------------
# 1ページ分の整え方
# --------------------------------------------------------------------------

def _comma_style(blocks: Sequence[TextBlock]) -> str:
    text = "".join(b.text for b in blocks)
    return "，" if text.count("，") + text.count(",") > text.count("、") else "、"


def process_page(blocks: List[TextBlock], page_w: float, page_h: float, image: Optional[Path],
                 config: ConversionConfig, page: int = 1, text_layer=None,
                 user_misreads: Sequence[Tuple[str, str]] = (),
                 layout_tables: Sequence[Tuple[float, float, float, float]] = ()) -> OcrPageResult:
    """1ページ分の行を整えて Markdown にする"""
    from omni_markitdown.utils import ocr_vision  # opencv が無くても読み込める（中で確かめる）

    issues: List[Dict] = []
    notes: List[str] = []
    blocks = ocr_post.drop_contained_duplicates(blocks)
    line_h = ocr_post.median_line_size(blocks)

    # FAX の送受信記録
    fax_line = ""
    if config.ocr_fax_header:
        hits = set(ocr_post.find_fax_lines(blocks, page_h))
        if hits:
            fax_line = ocr_post.fax_record_line([blocks[i].text for i in sorted(hits)])
            blocks = [b for i, b in enumerate(blocks) if i not in hits]

    doubtful_lines: List[str] = []
    bw = None
    if image is not None and (config.ocr_checkboxes or config.ocr_tables):
        bw = ocr_vision.load_binary(image)
    ruled = ocr_vision.find_ruled_tables(bw, line_h or 20) if (config.ocr_tables and bw is not None) else []

    # 下向き矢印（罫線の表の中は、縦の区切り線などを矢印と取り違えやすいので直さない）
    for b in blocks:
        if ocr_post.looks_down_arrow(b.text, b.bbox, line_h):
            cx, cy = (b.bbox[0] + b.bbox[2]) / 2, (b.bbox[1] + b.bbox[3]) / 2
            if not any(t.cell_of(cx, cy) is not None for t in ruled):
                b.text = "↓"

    # 途中を読み飛ばした行の読み直し
    if image is not None and config.ocr_reread_skips:
        cv2, np = ocr_vision._cv()
        pixels = cv2.imdecode(np.fromfile(str(image), np.uint8), cv2.IMREAD_COLOR) if cv2 is not None else None
        if pixels is not None:
            filled, doubtful = reread.fill_skipped(blocks, pixels)
            issues += [ocr_post.issue(page, "読み飛ばしを補正", b.text, "読み直して抜けていた文字を補った。原本で確認")
                       for b in filled]
            doubtful_lines = [b.text for b in doubtful]

    # 文字層との照合
    if text_layer and config.ocr_crosscheck_text_layer:
        from omni_markitdown.utils.ocr_textlayer import crosscheck

        def make_block(text, bbox, anchor):
            return TextBlock(text=text, bbox=bbox, is_vertical=False, confidence=0.5,
                             order=(anchor.order + 0.001) if anchor and anchor.order is not None else None,
                             group=anchor.group if anchor else None)
        blocks, notes = crosscheck(blocks, text_layer, line_h, make_block)
        for n in notes:
            issues.append(ocr_post.issue(page, "文字層から補正", n[:60],
                                         "スキャナ・スマホの文字層から持ち込んだ文字。原本で確認"))
        if any(b.order is None for b in blocks):
            for b in blocks:
                b.order = None  # 読み順が付いていない行が混ざったら XY-cut で並べ直す

    # 行末の「.」（読点の読み違い）
    comma = _comma_style(blocks)
    for b in blocks:
        if not b.is_vertical:
            b.text = ocr_post.fix_line_end_period(b.text, comma)

    # 要確認: 読み飛ばしの疑い・信頼度の低い行（照合リストのみ。本文は直さない）
    found = ocr_post.line_issues(blocks, page, line_h)
    listed = {i["value"] for i in found if i["kind"] == "読み飛ばしの疑い"}
    issues += found + [ocr_post.issue(page, "読み飛ばしの疑い", s, "行の長さの割に文字が少なく、読み直しても決められなかった")
                       for s in doubtful_lines if s not in listed]

    # チェック欄
    if config.ocr_checkboxes:
        for ctx in ocr_vision.apply_checkboxes(blocks, bw, line_h or 20):
            issues.append(ocr_post.issue(page, "チェック欄", ctx, "印の有無を画像で判定できなかった（☐？）"))

    blocks = sort_blocks_reading_order(blocks)

    # 罫線の表と、レイアウト認識モデルが見つけた表
    tables: List[Tuple[int, str]] = []
    if config.ocr_tables and bw is not None and blocks:
        for t in ruled:
            cells: Dict[Tuple[int, int], List[str]] = {}
            used: List[int] = []
            for i, b in enumerate(blocks):
                if b.is_vertical:
                    continue
                cx, cy = (b.bbox[0] + b.bbox[2]) / 2, (b.bbox[1] + b.bbox[3]) / 2
                cell = t.cell_of(cx, cy)
                if cell is not None:
                    cells.setdefault(cell, []).append(b.text)
                    used.append(i)
            md = ocr_vision.table_markdown(cells, len(t.ys) - 1, len(t.xs) - 1) if len(used) >= 3 else ""
            if md:
                tables.append((min(used), md))
                for i in used:
                    blocks[i].text = ""  # 表に入れた行は本文から外す（位置は表の挿入に使う）
        tables += _layout_tables(blocks, image, layout_tables, ruled, line_h)
        if tables:
            # 本文から外した行は空の行として残っているので、挿入位置を数え直してから消す
            keep: List[TextBlock] = []
            remap: Dict[int, int] = {}
            for i, b in enumerate(blocks):
                remap[i] = len(keep)
                if b.text:
                    keep.append(b)
            tables = sorted((remap[pos], md) for pos, md in tables)
            blocks = keep

    md = blocks_to_markdown(blocks, keep_lines=config.ocr_keep_lines, tables=tables)
    md = ocr_post.apply_misreads(md, ocr_post.COMMON_MISREADS)
    if user_misreads:
        md = ocr_post.apply_misreads(md, user_misreads)
    if fax_line:
        md = fax_line + ("\n\n" + md if md else "")
    issues += ocr_post.text_issues(md, page)
    return OcrPageResult(md, issues, notes)


def _layout_tables(blocks: List[TextBlock], image: Optional[Path], boxes: Sequence[Tuple[float, float, float, float]],
                   ruled: Sequence, line_h: Optional[float]) -> List[Tuple[int, str]]:
    """モデルが見つけた表をマスごとに読み直し、(挿入位置, Markdown) を返す。表に入れた行は空にする"""
    from omni_markitdown.utils import ocr_vision

    out: List[Tuple[int, str]] = []
    img = None
    for x0, y0, x1, y1 in boxes:
        # 罫線から組めた表は、そちらを使う
        if any(t.bbox[0] < x1 and x0 < t.bbox[2] and t.bbox[1] < y1 and y0 < t.bbox[3] for t in ruled):
            continue
        used = [i for i, b in enumerate(blocks) if b.text
                and x0 <= (b.bbox[0] + b.bbox[2]) / 2 <= x1 and y0 <= (b.bbox[1] + b.bbox[3]) / 2 <= y1]
        old = "".join(blocks[i].text for i in used)
        # 縦書きの表と、印を画像で確かめたチェック欄は、読み直すと崩れるので触らない
        if not used or any(blocks[i].is_vertical for i in used) or any(c in old for c in "☑☐"):
            continue
        if img is None:
            cv2, np = ocr_vision._cv()
            img = cv2.imdecode(np.fromfile(str(image), np.uint8), cv2.IMREAD_COLOR)
        rows = cell_tables.read_table(img, (x0, y0, x1, y1), line_h)
        if not rows or sum(any(r[c] for r in rows) for c in range(len(rows[0]))) < 2:
            continue
        if len("".join(map("".join, rows))) < 0.6 * len(old):
            continue  # 読めた文字が大幅に減るなら、元の行のほうがよい
        md = ocr_vision.table_markdown({(r, c): [s] for r, row in enumerate(rows) for c, s in enumerate(row) if s},
                                       len(rows), len(rows[0]))
        if md:
            out.append((min(used), md))
            for i in used:
                blocks[i].text = ""
    return out


def ocr_pages(images: Sequence[Path], config: ConversionConfig,
              text_layers: Optional[Sequence] = None,
              page_numbers: Optional[Sequence[int]] = None) -> List[OcrPageResult]:
    """画像ごとに OCR して整えた結果を返す（images と同じ順）

    text_layers: 画像ごとの文字層の行（ocr_textlayer.LayerLine の一覧。無ければ None）"""
    user_misreads = ocr_post.load_misreads(config.ocr_misreads_file)
    out: List[OcrPageResult] = []
    with tempfile.TemporaryDirectory(prefix="omni_deskew_") as tmp:
        # ゆがんだページは、まっすぐにした画像に差し替えて、OCR も後処理もその画像で行う
        straight: List[Optional[Deskewed]] = []
        found: List[Sequence[Tuple[float, float, float, float]]] = []
        for k, img in enumerate(images):
            dst = Path(tmp) / f"page{k:05d}.png"
            layout = page_layout.analyze(img, dst, config.ocr_deskew) if config.ocr_layout_model else None
            if layout:
                straight.append(layout.fixed)
                found.append(layout.tables)
            else:
                straight.append(deskew_file(img, dst) if config.ocr_deskew else None)
                found.append(())
        sources = [d.path if d else img for d, img in zip(straight, images)]
        xmls = run_ndlocr_xml(sources, config)
        for k, (img, fixed) in enumerate(zip(sources, straight)):
            xml = xmls.get(img, "")
            blocks, w, h = parse_ndlocr_page(xml) if xml else ([], 0.0, 0.0)
            layer = text_layers[k] if text_layers else None
            if layer and fixed:
                layer = fixed.move_lines(layer)
            page = page_numbers[k] if page_numbers else k + 1
            res = process_page(blocks, w, h, img, config, page, layer, user_misreads, found[k])
            res.lines_count = len(blocks)
            res.vertical = sum(1 for b in blocks if b.is_vertical) > len(blocks) / 2
            res.straightened = fixed is not None
            res.deskew_angle = fixed.angle if fixed else 0.0
            out.append(res)
    return out


def ocr_images_to_markdown(images: Sequence[Path], config: ConversionConfig) -> List[str]:
    """画像ごとに OCR した Markdown を返す（images と同じ順）"""
    return [r.markdown for r in ocr_pages(images, config)]


# --------------------------------------------------------------------------
# 画像ファイル用エンジン
# --------------------------------------------------------------------------

class OcrEngine(BaseEngine):
    """画像ファイル（スキャン画像・写真）を ndlocr-lite で文字にするエンジン"""

    SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}

    def can_handle(self, path: Path) -> bool:
        return path.suffix.lower() in self.SUPPORTED_EXTENSIONS

    def convert(self, path: Path, config: ConversionConfig, output_dir: Path) -> ConversionResult:
        verify_file_readable(path, config.max_file_size_mb)

        if not is_ocr_available(config) or not (config.enable_ocr or config.auto_ocr):
            if config.enable_ocr:
                raise OcrUnavailableError(INSTALL_HINT)
            # OCRが無いときは、偽の文字を出さず、画像の参照と警告だけを返す
            warning = "OCRエンジン（ndlocr-lite）が無いため、画像内の文字は読み取っていません。"
            try:
                rel = Path(os.path.relpath(path, output_dir)).as_posix()
            except ValueError:  # Windows でドライブが違う場合
                rel = path.as_uri()
            md = f"![{path.stem}]({rel})\n\n> ⚠️ {warning}"
            return ConversionResult(
                markdown=md, source_path=path,
                metadata={"format": "image", "ocr": False, "warnings": [warning + " " + INSTALL_HINT]},
            )

        res = ocr_pages([path], config)[0]
        md = res.markdown
        if config.ocr_page_links:
            try:
                rel = Path(os.path.relpath(path, output_dir)).as_posix()
            except ValueError:
                rel = path.as_uri()
            md = f"[📄 原本]({rel})\n\n" + md
        return ConversionResult(
            markdown=md,
            source_path=path,
            metadata={
                "format": "ocr",
                "ocr": True,
                "engine": "ndlocr-lite",
                "lines_count": res.lines_count,
                "ocr_check": extract_check_items(md, 1) + res.issues,
                "vertical": res.vertical,
                "deskew_angle": res.deskew_angle,
            },
        )
