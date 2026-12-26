"""ルールによる照合 — B0(完全一致) · B1(+ 正規化) · B2(+ 類似度による候補の順位付け)。

判定は 3 通り。
  auto      請求先が 1 件に決まり、金額も一致(または手数料の差引) → 自動消込
  confirm   請求先は 1 件に決まったが金額が合わない(一部入金・合算など) → 人が確認
  suspense  請求先が決まらない → 仮受金。B2 はここに候補を出すだけで、確定はしない
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations

from normalize import fold_voiced, normalize

FEE_LIMIT = 880      # 振込手数料の差引とみなす上限(円)
TOP_K = 10
_CORP = {"株式会社": "ｶ", "有限会社": "ﾕ", "合同会社": "ﾄﾞ"}


@dataclass(frozen=True)
class Weights:
    """B2 の重みとしきい値。開発用データだけで決める(evaluate.py tune)。"""
    total: float = 0.4   # 今回請求額と一致(手数料の差引を含む)
    combo: float = 0.2   # 当期発生分の組み合わせと一致
    due: float = 0.1     # 回収予定日に近い
    tau: float = 0.9     # これ以上なら提案する
    margin: float = 0.05  # 2 位との差がこれ以上なら提案する


@dataclass
class Result:
    outcome: str
    code: str | None = None
    ranked: list = field(default_factory=list)   # [(点数, 請求先)] 上位 TOP_K
    proposal: str | None = None


def amount_match(amount: int, opened: dict) -> str | None:
    """金額の照合。total には繰越が含まれるので、複数月の合計には items(当期発生分の残額)だけを使う。"""
    if amount == opened["total"]:
        return "total"
    if 0 < opened["total"] - amount <= FEE_LIMIT:
        return "fee"
    left = [x["remaining"] for x in opened["items"]]
    for n in range(1, min(3, len(left)) + 1):
        if any(sum(c) == amount for c in combinations(left, n)):
            return "combo"
    return None


def similarity(a: str, b: str) -> float:
    """0〜1。編集距離の比と、片方がもう片方を含む場合(支店名が付く・途中で切れる)の大きい方。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    score = 1 - prev[-1] / max(len(a), len(b))
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 3 and long_.startswith(short):
        score = max(score, 0.6 + 0.35 * len(short) / len(long_))
    return score


def _grams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


class Matcher:
    def __init__(self, parties: list[dict], level: str, weights: Weights = Weights(), alias_after: int | None = 1):
        """alias_after: 人が確認した名義を何回目で有効にするか。None なら学習しない。"""
        assert level in ("B0", "B1", "B2")
        self.level, self.w, self.alias_after = level, weights, alias_after
        self.due = {p["code"]: p["due_day"] for p in parties}
        self.exact: dict[str, set] = defaultdict(set)
        self.normal: dict[str, set] = defaultdict(set)
        self.keys: dict[str, set] = defaultdict(set)     # 請求先 → 類似度の比較に使う名前
        self.grams: dict[str, set] = defaultdict(set)
        self._seen: Counter = Counter()
        for p in parties:
            for a in p["aliases"]:
                self._add_exact(p["code"], a)
            for n in _registered_forms(p):
                self._add_exact(p["code"], n)
            for n in (p["name_kana"], p["name"], *p["store_names"], *p["aliases"]):
                self._add_normal(p["code"], n)

    def _add_exact(self, code, name):
        self.exact[name].add(code)

    def _add_normal(self, code, name):
        key = normalize(name)
        if not key:
            return
        self.normal[key].add(code)
        folded = fold_voiced(key)
        self.keys[code].add(folded)
        for g in _grams(folded):
            self.grams[g].add(code)

    def learn(self, payer: str, code: str) -> None:
        """仮受金を人が解決したあとに呼ぶ。名義マスタへの登録にあたる。"""
        if self.alias_after is None:
            return
        self._seen[payer, code] += 1
        if self._seen[payer, code] >= self.alias_after:
            self._add_exact(code, payer)
            self._add_normal(code, payer)

    def match(self, payment: dict, opened: dict) -> Result:
        codes = self.exact.get(payment["payer"]) or set()
        if not codes and self.level != "B0":
            codes = self.normal.get(normalize(payment["payer"])) or set()
        if len(codes) == 1:
            code = next(iter(codes))
            how = amount_match(payment["amount"], opened[code])
            return Result("auto" if how in ("total", "fee") else "confirm", code)
        r = Result("suspense")
        if self.level == "B2":
            r.ranked = self.rank(payment, opened)
            r.proposal = self.propose(r.ranked)
        return r

    def features(self, payment: dict, opened: dict) -> list[tuple]:
        """候補ごとの (請求先, 名義の類似度, 金額一致, 組み合わせ一致, 期日が近い)。"""
        name = fold_voiced(normalize(payment["payer"]))
        hits = Counter(c for g in _grams(name) for c in self.grams.get(g, ()))
        near = {c for c, _ in sorted(hits.items(), key=lambda x: (-x[1], x[0]))[:60]}
        amounts = {c: amount_match(payment["amount"], o) for c, o in opened.items()}
        out = []
        for c in sorted(near | {c for c, how in amounts.items() if how}):
            how = amounts[c]
            gap = abs(payment["day"] - self.due[c])
            out.append((c, max(similarity(name, k) for k in self.keys[c]), how in ("total", "fee"), how == "combo", gap <= 3))
        return out

    def rank(self, payment: dict, opened: dict) -> list:
        return rank_features(self.features(payment, opened), self.w)

    def propose(self, ranked: list) -> str | None:
        return propose(ranked, self.w)


def rank_features(feats: list[tuple], w: Weights) -> list:
    scored = [(round(s + w.total * t + w.combo * m + w.due * d, 6), c) for c, s, t, m, d in feats]
    return sorted(scored, key=lambda x: (-x[0], x[1]))[:TOP_K]


def propose(ranked: list, w: Weights) -> str | None:
    if not ranked or ranked[0][0] < w.tau:
        return None
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < w.margin:
        return None
    return ranked[0][1]


def _registered_forms(p: dict) -> list[str]:
    """請求先マスタのカナ名と法人格から作る、全銀形式の正式名義。"""
    import unicodedata
    small = str.maketrans("ァィゥェォッャュョヮ", "アイウエオツヤユヨワ")
    half = {unicodedata.normalize("NFKC", chr(c)): chr(c) for c in range(0xFF66, 0xFF9E)}
    half |= {"\u3099": "ﾞ", "\u309a": "ﾟ", "ー": "-"}
    kana = "".join(half.get(d, d) for d in unicodedata.normalize("NFD", p["name_kana"].translate(small)))
    mark = _CORP[p["corp"]]
    return [f"{mark}){kana}" if p["front"] else f"{kana}({mark}"]
