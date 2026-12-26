"""振込依頼人名の正規化。請求先マスタ側のカナ名・名義にも同じ関数をかけて比べる。"""
from __future__ import annotations

import re
import unicodedata

_SMALL = str.maketrans("ァィゥェォッャュョヮヵヶ", "アイウエオツヤユヨワカケ")
_SPELLED = re.compile("カブシキガイシヤ|ユウゲンガイシヤ|ゴウドウガイシヤ|株式会社|有限会社|合同会社")
_MARK_FRONT = re.compile(r"^[(（]?(カ|ユ|ド)[).）]")
_MARK_BACK = re.compile(r"[(（.](カ|ユ|ド)[)）]?")
_DROP = re.compile(r"[\s\-ー－‐−.・()（）]")
_VOICED = re.compile("[\u3099\u309a]")


def normalize(s: str) -> str:
    """半角 → 全角、小書き → 大書き、法人略語・長音・空白・記号を除く。"""
    s = unicodedata.normalize("NFKC", s).upper().translate(_SMALL)
    s = _SPELLED.sub("", s)
    s = _MARK_FRONT.sub("", s)
    s = _MARK_BACK.sub("", s, count=1)
    return _DROP.sub("", s)


def fold_voiced(s: str) -> str:
    """濁点・半濁点を落とす。類似度の計算だけに使い、確定には使わない(別の名前まで一致するため)。"""
    return _VOICED.sub("", unicodedata.normalize("NFD", s))
