"""個人情報のマスク — インデックスに入れる前に、連絡先と番号、プレイヤー名をタグに置き換える。

形で見分けられるもの(メール · 電話 · 郵便番号 · カード番号 · マイナンバー)と、一覧にあるプレイヤー名だけを隠す。
文章中の本名 · 住所の町名以下 · SNS の ID は見分けられない — 「個人情報がない」ことの保証ではない。
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

TAGS = {"card": "[カード番号]", "my_number": "[マイナンバー]", "email": "[メールアドレス]",
        "phone": "[電話番号]", "postal": "[郵便番号]", "player": "[プレイヤー名]"}

# 全角の英数字 · 記号といろいろなダッシュをそろえる。1 文字 → 1 文字なので、見つけた位置を元の文章にそのまま使える。
_FOLD = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)} | {0x3000: 0x20} | {ord(c): 0x2D for c in "‐‑‒–—―−ーｰ"}

# 2 で始まるのは 2200〜2204 と 2221〜2720 だけ — 表やグラフの年の並び(2000 2005 2010 2015)が検査数字まで合ってしまうことがある。
_CARD = re.compile(r"(?<![0-9])(?:(?:[3-6][0-9]{3}|220[0-4]|222[1-9]|22[3-9][0-9]|2[3-6][0-9]{2}|27[01][0-9]|2720)(?:[ -]?[0-9]{4}){3}|3[47][0-9]{2}[ -]?[0-9]{6}[ -]?[0-9]{5})(?![0-9])")
_MY_NUMBER = re.compile(r"(?<![0-9])(?<![0-9][ -])[0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4}(?![0-9])(?!-[0-9]| [0-9]{4})")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,5}\.[A-Za-z]{2,24}")
_PHONE = re.compile(r"(?<![0-9])(?<![0-9][.-])(?:\(?0(?:[ ()-]{0,2}[0-9]){9,10}|\+[1-9](?:[ ()-]{0,2}[0-9]){8,14})(?![0-9])")
# 点で区切った電話番号は、日本の桁の並びのときだけ — バージョン番号や IP アドレスを隠さないように。
_PHONE_DOTS = re.compile(r"(?<![0-9])(?<![0-9][.-])(?:0[5789]0\.[0-9]{4}\.[0-9]{4}|\+81\.[5789]0\.[0-9]{4}\.[0-9]{4}"
                         r"|(?=(?:\.?[0-9]){10}(?![0-9]))0[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{3,4}"
                         r"|\+81(?=(?:\.?[0-9]){9}(?![0-9]))\.[1-9][0-9]{0,3}\.[0-9]{1,4}\.[0-9]{4})(?![0-9])(?!\.[0-9])")
_POSTAL = re.compile(r"〒 ?[0-9]{3}-?[0-9]{4}(?![0-9])")
_WORD = re.compile(r"[A-Za-z0-9_]")


def _digits(s: str) -> list[int]:
    return [int(c) for c in s if c in "0123456789"]


def _luhn(s: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(_digits(s))):
        d = d * 2 if i % 2 else d
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def _my_number(s: str) -> bool:
    """検査用数字(総務省令の計算式)が合う 12 桁だけ — ただの 12 桁の番号をできるだけ隠さないように。"""
    *body, check = _digits(s)
    r = sum(d * (n + 1 if n <= 6 else n - 5) for n, d in enumerate(reversed(body), 1)) % 11
    return check == (0 if r <= 1 else 11 - r)


# 先のものほど優先する(重なったときのタグの選び方)。
_RULES = (("card", _CARD, _luhn), ("my_number", _MY_NUMBER, _my_number), ("email", _EMAIL, None),
          ("phone", _PHONE, None), ("phone", _PHONE_DOTS, None), ("postal", _POSTAL, None))


def fold(text: str) -> str:
    """全角 · 半角をそろえる。長さは変わらない — 見つけた位置を元の文章にそのまま使える。"""
    return text.translate(_FOLD)


def name_pattern(name: str) -> str:
    """そろえた名前 → 正規表現。英数字の名前は単語の途中では当てない(rin が string を壊さないように)。
    日本語には単語の境界がないので、そのまま探す。"""
    left = r"(?<![A-Za-z0-9_])" if _WORD.match(name[0]) else ""
    right = r"(?![A-Za-z0-9_])" if _WORD.match(name[-1]) else ""
    return left + re.escape(name) + right


class Masker:
    """names: 隠すプレイヤー名。大文字 · 小文字と全角 · 半角の違いは無視する。

    keep: 業務の言葉と同じなので隠さない名前(「判定」という名前のプレイヤーがいても、文章中の「判定」を消さない)。
    sections: 人が自由に書いた節の見出し行。指定すると、名前は最初の見出しより後ろだけで隠す — 項目名やタイトルを壊さないように。
    見出しが 1 つも見つからない文章では、隠し漏らさないよう全体で隠す。連絡先と番号は、いつも全体で隠す。
    """

    def __init__(self, names: Iterable[str] = (), *, keep: Iterable[str] = (), sections: Iterable[str] = ()):
        folded = {fold(n.strip()) for n in names if n and n.strip()}
        kept = {fold(k.strip()).lower() for k in keep}
        self.kept = sum(n.lower() in kept for n in folded)
        folded = {n for n in folded if n.lower() not in kept}
        self._sections = frozenset(fold(x.strip()) for x in sections)
        # 1 文字の名前は隠せない(文章のほとんどが消える) — 数だけを残し、呼び出し側が知らせる。
        self.too_short = sum(len(n) < 2 for n in folded)
        self._names = [(n.lower(), n) for n in sorted(folded, key=len, reverse=True) if len(n) >= 2]

    def _spans(self, folded: str):
        for kind, pattern, valid in _RULES:
            for m in pattern.finditer(folded):
                if valid is None or valid(m.group()):
                    yield m.start(), m.end(), kind
        free, headings = self._free_text(folded)
        lower = folded.lower()
        for low, name in self._names:
            if low not in lower:
                continue
            for m in re.finditer(name_pattern(name), folded, re.IGNORECASE):
                if m.start() >= free and not any(a <= m.start() and m.end() <= b for a, b in headings):
                    yield m.start(), m.end(), "player"

    def _free_text(self, folded: str) -> tuple[int, list[tuple[int, int]]]:
        """(名前を隠し始める位置, その中の見出し行の範囲)。見出しは決まった文字列と行ごと一致するものだけ — 書き手の文章は外れない。"""
        found, at = [], 0
        for line in folded.split("\n") if self._sections else ():
            if line.strip() in self._sections:
                found.append((at, at + len(line)))
            at += len(line) + 1
        return (found[0][0] if found else 0), found

    def mask(self, text: str) -> tuple[str, Counter]:
        """(隠した文章, 種類ごとの件数)。元の値はどこにも残さない。"""
        rank = list(TAGS)
        merged: list[list] = []
        for start, end, kind in sorted(self._spans(fold(text))):
            if merged and start < merged[-1][1]:         # 重なったら 1 つにまとめる — 端が残らないように
                last = merged[-1]
                last[1] = max(last[1], end)
                last[2] = min(last[2], kind, key=rank.index)
            else:
                merged.append([start, end, kind])
        out, at = [], 0
        for start, end, kind in merged:
            out += [text[at:start], TAGS[kind]]
            at = end
        return "".join(out) + text[at:], Counter(k for _, _, k in merged)
