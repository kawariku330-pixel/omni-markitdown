"""OCR の行単位の後処理と、照合リストに出す「要確認」の候補

- 行頭のラベル（①・ⅰ・（例）・（注）・→ など）と、右端まで届かない行で改行を残す判定
- FAX の送受信記録（「From: … P.001/002」）の行を見分ける
- 細長い枠の記号のかけらを下向き矢印「↓」に戻す
- よくある読み違いの辞書（文脈つき）と、利用者の辞書ファイル（TSV）
- 読点の読み違い（行末の「かつ.」）、「~」→「～」、日付の直後の「.百選」
- 要確認の候補: 読み飛ばしの疑い・信頼度の低い行・長い見出し・崩れた日付・箇条の読み落とし
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

_JA = r"぀-ヿ㐀-鿿＀-￯"
_KANA_KANJI = r"぀-ヿ㐀-鿿"

# --------------------------------------------------------------------------
# 行頭のラベル
# --------------------------------------------------------------------------

# どんな場合でも、ここから新しい行（箇条・注記）が始まる
LABEL_STRONG_RE = re.compile(
    r"^(?:[①-⑳㉑-㉟㊱-㊿]|[ⅰ-ⅹⅠ-Ⅹ]|[ivx]{1,4}[)）.．]|"
    r"[（(](?:例|注|参考|備考|理由|答|問|設例|事例)[0-9０-９]*[）)]|"
    r"[∵∴→↓⇔⇒＝【◆◇■□☑☐●○◎▶▷・※＊]|"
    r"[（(](?:[a-zａ-ｚA-ZＡ-Ｚ]|[ア-ンｱ-ﾝ]|[イロハニホヘト]|[0-9０-９]{1,2}|[一二三四五六七八九十]{1,3})[）)]|"
    r"第[0-9０-９一二三四五六七八九十]+[　 ]?(?![条項号年月日回巻頁部章節款目])|"
    r"[①-⑳][-－‐][0-9０-９])"
)
# 前の行が文の終わりか、右端まで届いていないときだけラベルとみなす（本文の「2倍」などと区別する）
LABEL_WEAK_RE = re.compile(
    r"^(?:[0-9０-９]{1,2}(?:[.．、　 ]|(?![0-9０-９年月日条項号円万千百件回名歳時分秒％%.,，．:：/／～~\-]))|"
    r"[a-zａ-ｚA-ZＡ-Ｚ][　 .．)）]|[アイウエオカキクケコサシスセソタチツテト][　 ]|"
    r"[ア-ト](?=[" + _KANA_KANJI + r"]{2}))"
)
SENTENCE_END_RE = re.compile(r"[。．.!?！？」』）)\]】:：]$")


def starts_with_label(text: str, prev_ended: bool) -> bool:
    if LABEL_STRONG_RE.match(text):
        return True
    return prev_ended and bool(LABEL_WEAK_RE.match(text))


# --------------------------------------------------------------------------
# FAX の送受信記録
# --------------------------------------------------------------------------

FAX_RE = re.compile(
    r"(?:From\s*[:：]|FROM\s*[:：]|TO\s*[:：]|To\s*[:：]|FAX|ＦＡＸ|"
    r"P\.?\s*[0-9]{1,3}\s*/\s*[0-9]{1,3}|#\s*[0-9]{3,}|"
    r"[0-9]{4}\s*/\s*[0-9]{1,2}\s*/\s*[0-9]{1,2}\s*[0-9]{1,2}\s*:\s*[0-9]{2})"
)
_FAXISH_CHARS = re.compile(r"^[\s0-9０-９:/：／#＃.\-()（）A-Za-zＡ-Ｚ年月日時分]+$")


def find_fax_lines(blocks, page_height: float) -> List[int]:
    """ページの上端（と下端）の帯にある FAX の送受信記録の行の番号を返す"""
    if not page_height:
        return []
    top = [i for i, b in enumerate(blocks) if b.bbox[3] <= page_height * 0.065]
    bottom = [i for i, b in enumerate(blocks) if b.bbox[1] >= page_height * 0.955]
    hits: List[int] = []
    for band in (top, bottom):
        if any(FAX_RE.search(blocks[i].text) for i in band):
            # 帯の中の行のうち、FAX の記録らしいもの（送信元の名前・電話番号・日時）
            hits += [i for i in band if FAX_RE.search(blocks[i].text)
                     or _FAXISH_CHARS.match(blocks[i].text) or len(blocks[i].text) <= 20]
    return hits


def fax_record_line(texts: Sequence[str]) -> str:
    """FAX の記録行を1行にまとめる（重なって読まれた同じ文字列は1回だけ）"""
    uniq: List[str] = []
    for t in sorted(set(t.strip() for t in texts if t.strip()), key=len, reverse=True):
        squashed = re.sub(r"\s", "", t)
        if not any(squashed in re.sub(r"\s", "", u) for u in uniq):
            uniq.append(t)
    return "> 📠 FAX の送受信記録: " + " ／ ".join(uniq)


# --------------------------------------------------------------------------
# 矢印
# --------------------------------------------------------------------------

ARROW_TOKEN_RE = re.compile(r"^[-－‐ー◆・.．|｜!！lI1１↓7７>＞}｝》→'’)\]）〕」:：\s]{1,4}$")


def looks_down_arrow(text: str, bbox, line_h: float) -> bool:
    """細長い縦の枠に、矢印のかけらのような記号だけが入っている行か"""
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    if not ARROW_TOKEN_RE.match(text) or text.strip() == "↓":
        return False
    return w <= line_h * 1.1 and h >= line_h * 1.4 and h >= w * 1.6


# --------------------------------------------------------------------------
# 読み違いの辞書
# --------------------------------------------------------------------------

# (正規表現, 置き換え)。字の形が似ていて、文脈で確実に直せるものだけ
COMMON_MISREADS: List[Tuple[str, str]] = [
    (r"消減(?=[しするさせ時事効])", "消滅"),
    (r"許害(?=行為|意思|の)", "詐害"),
    (r"幸連(?=性|関係)", "牽連"),
    (r"バターン", "パターン"),
    (r"区器", "凶器"),
    (r"日撃", "目撃"),
    (r"経験貝", "経験則"),
    (r"(共犯者の|被告人の|被疑者の|本人の)自由(?![なにのを権])", r"自白"),
    (r"自由(?=の任意性|の信用性|の補強|調書|法則)", "自白"),
    (r"(?<=[（(])工(?=[）)])", "エ"),
    (r"(?<=[（(])力(?=[）)])", "カ"),
    (r"(?<=[（(])夕(?=[）)])", "タ"),
    (r"(?<=[0-9０-９])\.(?=(?:[^\s\d]{0,4})?百選)", "，"),
    (r"贅拠", "論拠"),
    (r"(?<=[" + _KANA_KANJI + r"])~(?=[" + _KANA_KANJI + r"0-9０-９])|(?<=[0-9０-９])~(?=[0-9０-９])", "～"),
]

# スマホ・スキャナの文字層によくある読み違い（文字層から文字を持ち込む前に直す）
TEXT_LAYER_MISREADS: List[Tuple[str, str]] = [
    (r"最半」日召", "最判昭"),
    (r"半」日召", "判昭"),
    (r"日召(?=[0-9０-９])", "昭"),
    (r"しヽ", "い"),
    (r"ヽヽ", "い"),
]


def load_misreads(path: Optional[str]) -> List[Tuple[str, str]]:
    """利用者の読み違い辞書（TSV）を読む。

    1行に「誤り<TAB>正しい字」。誤りの欄が re: で始まれば正規表現として扱う。# で始まる行は注釈"""
    if not path:
        return []
    rules: List[Tuple[str, str]] = []
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) < 2:
            continue
        old, new = parts[0], parts[1]
        rules.append((old[3:] if old.startswith("re:") else re.escape(old), new))
    return rules


def apply_misreads(text: str, rules: Iterable[Tuple[str, str]]) -> str:
    for pat, rep in rules:
        text = re.sub(pat, rep, text)
    return text


def fix_line_end_period(text: str, comma: str) -> str:
    """行末の「かつ.」「前提に.」のように、かな・漢字の直後で行末にある「.」は読点の読み違い"""
    return re.sub(rf"(?<=[{_KANA_KANJI}])[.．]$", comma, text)


# --------------------------------------------------------------------------
# 手直し表
# --------------------------------------------------------------------------

def apply_manual_fixes(markdown: str, path: Optional[str]) -> Tuple[str, List[str]]:
    """手直し表（JSON）を当てる。当たらなかったものの説明を返す。

    [{"old": "誤り", "new": "正しい文"},
     {"start": "ここから", "end": "ここまで", "new": "差し替える文"}]  （start〜end を含めて差し替え）"""
    if not path:
        return markdown, []
    fixes = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    missed: List[str] = []
    for f in fixes:
        if "old" in f:
            if f["old"] in markdown:
                markdown = markdown.replace(f["old"], f.get("new", ""))
            else:
                missed.append(f"手直し表の「{f['old'][:30]}」が見つかりません")
        elif "start" in f and "end" in f:
            i = markdown.find(f["start"])
            j = markdown.find(f["end"], i + len(f["start"])) if i >= 0 else -1
            if i >= 0 and j >= 0:
                markdown = markdown[:i] + f.get("new", "") + markdown[j + len(f["end"]):]
            else:
                missed.append(f"手直し表の範囲「{f['start'][:20]}」〜「{f['end'][:20]}」が見つかりません")
    return markdown, missed


# --------------------------------------------------------------------------
# 要確認の候補（照合リストに出す。本文は直さない）
# --------------------------------------------------------------------------

def _weighted_len(text: str) -> float:
    return sum(0.5 if ord(c) < 0x2E80 else 1.0 for c in text)


def issue(page: int, kind: str, value: str, context: str = "") -> Dict:
    return {"page": page, "kind": kind, "value": value, "context": context.replace("|", "\\|"), "risky": True}


def line_issues(blocks, page: int, line_h: float) -> List[Dict]:
    """行ごとの要確認: 読み飛ばしの疑い・信頼度の低い行"""
    out: List[Dict] = []
    for b in blocks:
        x0, y0, x1, y1 = b.bbox
        size = (x1 - x0) if b.is_vertical else (y1 - y0)
        length = (y1 - y0) if b.is_vertical else (x1 - x0)
        if size <= 0:
            continue
        # 1行の高さ（縦書きは幅）が普通の行と同じくらいのときだけ見積もる（大きい見出し・2行分の枠は除く）
        if line_h and 0.7 * line_h <= size <= 1.4 * line_h:
            expected = length / size
            got = _weighted_len(b.text)
            if expected >= 8 and got < expected * 0.5 and expected - got >= 5:
                out.append(issue(page, "読み飛ばしの疑い", b.text,
                                 f"枠の長さから約{int(expected)}字入るはずが{int(got)}字"))
        if b.confidence < 0.3 and len(b.text) >= 3:
            out.append(issue(page, "信頼度の低い行", b.text, f"信頼度 {b.confidence:.2f}"))
    return out


_ERA = r"(?:明治|大正|昭和|平成|令和|[明大昭平令])"
BROKEN_DATE_RES = [
    re.compile(rf"(?:最[高大]?[判決]|[高地]判|[高地]決|判決|決定)?{_ERA}[0-9０-９]{{4,6}}(?![0-9０-９年])"),
    re.compile(rf"{_ERA}元?[0-9０-９]{{1,2}}[.．・][0-9０-９]{{3,4}}[.．・]?(?![0-9０-９])"),
]
_DATE_RE = re.compile(rf"{_ERA}(元|[0-9０-９]{{1,2}})[.．・]([0-9０-９]{{1,2}})[.．・]([0-9０-９]{{1,2}})")


def _to_int(s: str) -> int:
    return int(s.translate(str.maketrans("０１２３４５６７８９", "0123456789")))


def text_issues(markdown: str, page: int) -> List[Dict]:
    """Markdown 全体を見た要確認: 長い見出し・崩れた日付・箇条の読み落とし"""
    out: List[Dict] = []
    for para in markdown.split("\n\n"):
        p = para.strip()
        if p.startswith("#"):
            head = p.lstrip("#").strip()
            if len(head) > 28 or "。" in head:
                out.append(issue(page, "長い見出し", head[:40], "見出しに本文がつながっている可能性"))
            continue
        for rx in BROKEN_DATE_RES:
            for m in rx.finditer(p):
                out.append(issue(page, "崩れた日付", m.group(0), p[max(0, m.start() - 10):m.end() + 10]))
        for m in _DATE_RE.finditer(p):
            mo, d = _to_int(m.group(2)), _to_int(m.group(3))
            if not (1 <= mo <= 12 and 1 <= d <= 31):
                out.append(issue(page, "崩れた日付", m.group(0), p[max(0, m.start() - 10):m.end() + 10]))
        # 「i暗示の危険…」のように i だけが残り、ii・ⅱ が無い
        if re.search(rf"(?<![A-Za-z])i(?=[{_KANA_KANJI}])", p) and not re.search(r"(?<![A-Za-z])ii|ⅱ", p):
            m = re.search(rf"(?<![A-Za-z])i(?=[{_KANA_KANJI}])", p)
            out.append(issue(page, "箇条の読み落とし", p[m.start():m.start() + 20], "ⅰだけ残り ⅱ以降が無い"))
    return out


def drop_contained_duplicates(blocks) -> List:
    """ほかの行の枠の中にほぼ収まり、文字もその行に含まれている行（NDLOCR の重複枠）を捨てる。
    例: 「氏名(名称) 株式会社 Bellega 様」の中に、もう1つ「Bellega」の枠がある"""
    def area(bb):
        return max(0.0, bb[2] - bb[0]) * max(0.0, bb[3] - bb[1])

    def squash(s):
        return re.sub(r"\s", "", s)

    drop = set()
    for i, a in enumerate(blocks):
        ta = squash(a.text)
        if not ta:
            continue
        for j, b in enumerate(blocks):
            if i == j or j in drop:
                continue
            tb = squash(b.text)
            if len(tb) <= len(ta) or ta not in tb:
                continue
            ix = max(0.0, min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0]))
            iy = max(0.0, min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1]))
            if area(a.bbox) and ix * iy >= 0.8 * area(a.bbox):
                drop.add(i)
                break
    return [b for k, b in enumerate(blocks) if k not in drop]


def median_line_size(blocks) -> float:
    sizes = [(b.bbox[2] - b.bbox[0]) if b.is_vertical else (b.bbox[3] - b.bbox[1]) for b in blocks]
    sizes = [s for s in sizes if s > 0]
    return statistics.median(sizes) if sizes else 0.0
