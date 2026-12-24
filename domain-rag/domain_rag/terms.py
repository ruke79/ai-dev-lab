"""質問 → キーワード検索語。日本語は分かち書きをしないので、文字種(漢字 · カタカナ · 英数字)の連続で区切る。

形態素解析ではない — ひらがなだけの語は拾われず(ベクトル検索が受け持つ)、漢字の複合語は丸ごと1語になる。
"""
from __future__ import annotations

import re
import unicodedata

MAX_TERMS = 8
STOP = {
    "場合", "方法", "必要", "質問", "回答", "何日", "何時", "何円", "何人", "以下", "以上", "理由", "教えて",
    "the", "and", "for", "what", "how", "why", "is", "are",
    "무엇", "어떻게", "언제", "어디", "있나요", "하나요", "인가요", "되나요", "알려", "주세요",
}
RUN = re.compile(r"[\u4e00-\u9fff\u3005]+|[\u30a1-\u30fa\u30fc]+|[A-Za-z0-9_][A-Za-z0-9_.\-]*|[\uac00-\ud7a3]+")


def extract(question: str) -> list[str]:
    text = unicodedata.normalize("NFKC", question)
    out: list[str] = []
    for m in RUN.finditer(text):
        t = m.group().strip(".-")
        if len(t) < 2 or t.lower() in STOP or t in STOP:
            continue
        if t.lower() not in (x.lower() for x in out):
            out.append(t)
    # 長い語ほど絞り込みが効く — 多ければ長いものから残す(順序は保つ)。
    if len(out) > MAX_TERMS:
        keep = set(sorted(out, key=len, reverse=True)[:MAX_TERMS])
        out = [t for t in out if t in keep]
    return out


def like_pattern(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
