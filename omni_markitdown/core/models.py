"""omni_markitdown データモデル定義
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple


@dataclass
class VisualAsset:
    """抽出された画像・図表アセット情報"""
    asset_id: str
    file_path: Path
    rel_path: str
    page_number: int
    index: int
    sha256: str
    width: Optional[int] = None
    height: Optional[int] = None
    bbox: Optional[Tuple[float, float, float, float]] = None  # (x0, y0, x1, y1)


@dataclass
class ExtractedNote:
    """抽出された脚注・コメント・注釈情報"""
    note_type: Literal["footnote", "comment", "annotation"]
    note_id: str
    content: str
    author: Optional[str] = None
    page_number: Optional[int] = None
    paragraph_index: Optional[int] = None


@dataclass
class ConversionConfig:
    """変換パイプライン設定"""
    extract_images: bool = True
    extract_notes: bool = True
    # True: 画像・PDFを必ずOCRする（OCRが使えなければエラー）
    # False: 画像とスキャンPDFだけ、OCRが使えれば自動でOCRする
    enable_ocr: bool = False
    # False にするとスキャンページ・画像の自動OCRをしない（enable_ocr=True が優先）
    auto_ocr: bool = True
    ocr_engine: str = "ndlocr"
    # ndlocr-lite の実行コマンド。未指定なら環境変数 OMNI_NDLOCR_CMD → PATH 上の ndlocr-lite の順に探す
    ndlocr_command: Optional[str] = None
    pdf_ocr_dpi: int = 200
    # 変換する PDF のページ（「1-3,8,20-」。1始まり）。None なら全ページ
    pages: Optional[str] = None
    # 各ページの先頭に、原本のページ番号の目印（<!-- p.12 -->）を置く
    page_markers: bool = False
    # ページをまたいで続く罫線の表を1つにつなぐ
    merge_tables: bool = True
    # 文字コード表が欠けて「�」になった文字を、OCR が使えればその文字だけ埋める
    repair_broken_text: bool = True
    # 傾いたスキャンをまっすぐにしてから OCR する
    ocr_deskew: bool = True
    # 追加モデル（--download-models）があれば、台形のゆがみ・横倒しも直し、罫線の無い表も読む
    ocr_layout_model: bool = True
    # 長さの割に文字が少ない行（途中の読み飛ばし）を読み直して補う
    ocr_reread_skips: bool = True
    # OCRしたページの先頭に、原本ページ画像（_assets/page_pNNN_*.jpg）へのリンクを置く
    ocr_page_links: bool = True
    # OCRで読んだ金額・日付・番号などの照合リスト（<出力名>.ocr_check.md）を書き出す
    ocr_check_list: bool = True
    # 1ページあたりの文字数がこれ未満ならスキャンPDFとみなす
    scanned_text_threshold: int = 20
    # スキャナ・スマホが付けた「見えない文字層」しか無いスキャンページの扱い
    #   "ocr": OCR し直し、文字層は読み飛ばしの穴埋めに使う（既定） / "keep": 文字層をそのまま使う（v1.1 までの動き）
    ocr_hidden_text_layer: str = "ocr"
    # 文字層がある OCR ページで、文字層と照らして読み飛ばし・行頭の番号の抜けを補う
    ocr_crosscheck_text_layer: bool = True
    # ブロックの中でも、箇条・ラベル・右端まで届かない行・字下げで改行を残す（False で従来どおり全部つなぐ）
    ocr_keep_lines: bool = True
    # チェック欄（□・口・図・凹 など）を画像で確かめて ☑／☐ にする
    ocr_checkboxes: bool = True
    # 罫線の表を画像から見つけて Markdown の表にする
    ocr_tables: bool = True
    # ページの上端・下端の FAX の送受信記録を本文から外し、1行にまとめる
    ocr_fax_header: bool = True
    # 利用者の読み違い辞書（TSV: 誤り<TAB>正しい字。re: で始めると正規表現）
    ocr_misreads_file: Optional[str] = None
    # 手直し表（JSON）。変換の最後に当てる（OCR 以外の形式にも当たる）
    fixes_file: Optional[str] = None
    # OCR の結果（XML）をキャッシュし、同じ画像は読み直さない
    ocr_cache: bool = True
    ocr_cache_dir: Optional[str] = None
    enable_audio_transcription: bool = False
    assets_dir: str = "_assets"
    max_file_size_mb: int = 100
    table_style: str = "github"
    model_dir: Optional[str] = None
    save_meta: bool = False


@dataclass
class ConversionResult:
    """変換結果"""
    markdown: str
    assets: List[VisualAsset] = field(default_factory=list)
    notes: List[ExtractedNote] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    source_path: Optional[Path] = None
