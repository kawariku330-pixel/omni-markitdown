"""ページ範囲の指定（「1-3,8,20-」）を読む"""

from __future__ import annotations

import re
import unicodedata
from typing import List


def parse_page_range(spec: str, total: int) -> List[int]:
    """「1-3,8,20-」を 0 始まりのページ番号の一覧（昇順・重複なし）にする。

    終わりが総ページ数を超える範囲は最後のページまでとする。範囲がまるごと外なら ValueError"""
    text = re.sub(r"[‐–—−ー~〜]", "-", unicodedata.normalize("NFKC", spec or "")).replace("、", ",")
    pages = set()
    for part in text.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:(-)\s*(\d+)?\s*)?", part)
        if not m:
            raise ValueError(f"ページ範囲の書き方が正しくありません: {spec!r}（例: 1-3,8,20-）")
        first = int(m.group(1))
        last = int(m.group(3)) if m.group(3) else (total if m.group(2) else first)
        if first < 1 or first > total or (m.group(3) and last < first):
            raise ValueError(f"ページ範囲が文書の外です: {part.strip()!r}（この文書は {total} ページ）")
        pages.update(range(first - 1, min(last, total)))
    return sorted(pages)
