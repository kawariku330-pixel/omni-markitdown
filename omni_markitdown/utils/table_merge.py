"""ページをまたいで続く表を1つにつなぐ

MinerU / DocVortex の「続きの表は列の並びと見出し行を見てつなぐ」という考え方を参考にした
（コードは使っていない）。つなぐのは、次がすべて成り立つときだけ:

- 前のページの最後が表で、ページの下のほうで終わっている
- 次のページの最初が表である（柱・ページ番号を除き、上に文字が無い）
- 列の数と、縦の罫線の位置が同じ
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

BBox = Tuple[float, float, float, float]

EDGE_TOLERANCE = 3.0      # 縦の罫線の位置のずれとして許す幅（pt）
BOTTOM_RATIO = 0.75       # 表の下端がページのこれより下なら、続きがありうる
MAX_HEADER_ROWS = 3


@dataclass
class PageTable:
    bbox: BBox
    rows: List[List[Optional[str]]]
    edges: List[float] = field(default_factory=list)  # 縦の罫線の x 座標


def column_edges(table) -> List[float]:
    """PyMuPDF の表から縦の罫線の位置を取り出す"""
    xs = sorted(x for r in table.rows for c in r.cells if c for x in (c[0], c[2]))
    out: List[float] = []
    for x in xs:
        if not out or x - out[-1] > EDGE_TOLERANCE:
            out.append(x)
    return out


def _same_columns(a: PageTable, b: PageTable) -> bool:
    return (len(a.edges) == len(b.edges) > 0
            and len(a.rows[0]) == len(b.rows[0])
            and all(abs(x - y) <= EDGE_TOLERANCE for x, y in zip(a.edges, b.edges)))


def _row_key(row) -> Tuple[str, ...]:
    return tuple("".join((c or "").split()) for c in row)


def _repeated_header_rows(a: PageTable, b: PageTable) -> int:
    """次のページの頭で繰り返されている見出し行の数"""
    n = 0
    for ra, rb in zip(a.rows[:MAX_HEADER_ROWS], b.rows):
        if _row_key(ra) != _row_key(rb):
            break
        n += 1
    return n


def merge_continued_tables(tables: Sequence[List[PageTable]], text_boxes: Sequence[Sequence[BBox]],
                           heights: Sequence[float], consecutive: Sequence[bool]) -> List[int]:
    """続きの表を前のページの表に足し、次のページからは取り除く（tables を直接書き換える）。

    text_boxes: ページごとの本文の行（柱・ページ番号を除いたもの）
    consecutive: そのページが、1つ前の要素と原本でも隣り合っているか
    戻り値は、表を前のページへ移したページの番号（0 始まり）"""
    moved: List[int] = []
    head: Optional[PageTable] = None  # 前のページの末尾で開いたままの表（つないだ先頭の表）
    tail: Optional[PageTable] = None  # その表の、前のページにある部分（列の位置の比較用）
    for i, page in enumerate(tables):
        ordered = sorted(page, key=lambda t: t.bbox[1])
        first = ordered[0] if ordered else None
        joined = False
        if (head is not None and tail is not None and first is not None and consecutive[i]
                and _same_columns(tail, first)
                and not any((b[1] + b[3]) / 2 < first.bbox[1] for b in text_boxes[i])):
            head.rows.extend(first.rows[_repeated_header_rows(head, first):])
            page.remove(first)
            moved.append(i)
            joined = True

        last = ordered[-1] if ordered else None
        if (last is None or last.bbox[3] < heights[i] * BOTTOM_RATIO
                or any((b[1] + b[3]) / 2 > last.bbox[3] for b in text_boxes[i])):
            head = tail = None
        else:
            head = head if (joined and last is first) else last
            tail = last
    return moved
