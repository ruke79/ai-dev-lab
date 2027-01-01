"""ルールによる照合 — B0(完全一致) · B1(+ 正規化) · B2(+ 類似度による候補の順位付け)。

判定は 3 通り。
  auto      請求先が 1 件に決まり、金額も一致(または手数料の差引) → 自動消込
  confirm   請求先は 1 件に決まったが金額が合わない(一部入金・合算など) → 人が確認
  suspense  請求先が決まらない → 仮受金。B2 はここに候補を出すだけで、確定はしない
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import re
from itertools import combinations

from normalize import fold_voiced, normalize

FEE_LIMIT = 880      # v1: 差額がこれ以下なら振込手数料の差引とみなす(円)
# v2: 手数料表にある金額だけを差引とみなす。銀行・金額帯・窓口/ネットの違いで出てくる額を広めに並べた仮の表。
# 導入先では、得意先が使う銀行の手数料表に置き換える
FEE_TABLE = frozenset([110, 145, 150, 154, 160, 165, 200, 220, 229, 250, 270, 275, 300, 330, 380, 385, 400, 440, 484, 490,
                       495, 500, 550, 600, 605, 660, 700, 715, 770, 800, 825, 880])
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
    min_sim: float = 0.0  # v2: 名義の類似度がこれ未満なら、金額が合っていても提案しない


@dataclass(frozen=True)
class Policy:
    """1 回目の測定(v1)のあとで変えたルール。

    guard: 商号と似ていない名義(個人名・屋号など)が、名義マスタを通じて一致したときの扱い
      none    金額が合えば自動消込
      unique  同じ金額で合う請求先がほかにあれば、人の確認に回す
      strict  つねに人の確認に回す
    """
    fees: frozenset | None = None
    guard: str = "none"
    # v3: 名義が「正式な商号 + 何か」(支店名など)で、そういう請求先が 1 社だけなら、金額が合わなくても提案する。
    # extend = 名義が商号より長い場合 / truncate = 名義が商号の途中で切れている場合
    prefix: str = "none"   # none / extend / both
    # v4: 英字だけの名義を、辞書でカナに直してから商号と比べる。1 社だけに一致すれば提案する
    latin: bool = False
    # v4: 名義による規則(支店名・辞書)と点数による提案が食い違ったら、名義の規則を優先する
    rule_first: bool = False
    # v5: 読みが同じ請求先がほかにあるときの扱い。法人略語や書き方の違いだけでは、どちらの会社か決められない
    #   none    区別しない
    #   unique  そのうちのどれかが同じ金額で合うなら、人の確認に回す
    #   always  つねに人の確認に回す
    homonym: str = "none"


V1 = Policy()
GUARD_SIM = 0.5
PREFIX_MIN = 4   # 接頭辞として認める最短の文字数(正規化後)


_WORD = re.compile("[A-Z]+")


def learn_lexicon(parties: list[dict]) -> dict[str, str]:
    """請求先マスタの「英字の商号」と「カナ名」から、英単語 → カナの辞書を作る。

    2 語の商号のカナ名をすべての位置で切ってみて、ほかの請求先からも支持される切り方を採る。
    どちらの語もマスタに 1 回しか出てこない商号は、切る位置が決まらないので使わない。
    """
    rows = []
    for p in parties:
        words = _WORD.findall(normalize(p["name"].replace(p["corp"], " ").replace(" ", "\0")).replace("\0", " "))
        if len(words) == 2 and not _WORD.search(normalize(p["name_kana"])):
            rows.append((words[0], words[1], normalize(p["name_kana"])))
    head, tail = defaultdict(Counter), defaultdict(Counter)
    for a, b, k in set(rows):
        for i in range(1, len(k)):
            head[a][k[:i]] += 1
            tail[b][k[i:]] += 1
    votes = defaultdict(Counter)
    for a, b, k in set(rows):
        scored = sorted(((head[a][k[:i]] + tail[b][k[i:]], i) for i in range(1, len(k))), reverse=True)
        if scored and scored[0][0] > 2 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            i = scored[0][1]
            votes[a][k[:i]] += 1
            votes[b][k[i:]] += 1
    return {w: c.most_common(1)[0][0] for w, c in sorted(votes.items())}


def to_kana(name: str, lexicon: dict[str, str]) -> str | None:
    """英字だけの名義を辞書の語に区切ってカナにする。区切れなければ None。"""
    if not name or not _WORD.fullmatch(name):
        return None
    best: list = [None] * (len(name) + 1)
    best[0] = ""
    for i in range(len(name)):
        if best[i] is None:
            continue
        for w, k in lexicon.items():
            if name.startswith(w, i) and best[i + len(w)] is None:
                best[i + len(w)] = best[i] + k
    return best[-1]


@dataclass
class Result:
    outcome: str
    code: str | None = None
    ranked: list = field(default_factory=list)   # [(点数, 請求先, 名義の類似度)] 上位 TOP_K
    proposal: str | None = None
    by_rule: str | None = None   # 点数によらない規則(支店名・辞書)による提案。しきい値を決め直すときに使う


def amount_match(amount: int, opened: dict, fees: frozenset | None = None) -> str | None:
    """金額の照合。total には繰越が含まれるので、複数月の合計には items(当期発生分の残額)だけを使う。"""
    if amount == opened["total"]:
        return "total"
    diff = opened["total"] - amount
    if (diff in fees) if fees else (0 < diff <= FEE_LIMIT):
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
    def __init__(self, parties: list[dict], level: str, weights: Weights = Weights(), alias_after: int | None = 1,
                 policy: Policy = V1, lexicon: dict | None = None):
        """alias_after: 人が確認した名義を何回目で有効にするか。None なら学習しない。
        lexicon: 英単語 → カナ。省略すると請求先マスタから作る(policy.latin のときだけ使う)。"""
        assert level in ("B0", "B1", "B2")
        self.level, self.w, self.alias_after, self.policy = level, weights, alias_after, policy
        self.official = {p["code"]: [fold_voiced(normalize(n)) for n in (p["name_kana"], p["name"], *p["store_names"])]
                         for p in parties}
        self.reading: dict[str, set] = defaultdict(set)   # 正規化したカナ名 → 請求先
        for p in parties:
            self.reading[normalize(p["name_kana"])].add(p["code"])
        self.kana = {p["code"]: normalize(p["name_kana"]) for p in parties}
        self.due = {p["code"]: p["due_day"] for p in parties}
        self.names: dict[str, set] = defaultdict(set)   # 正規化した商号・屋号 → 請求先(学習した名義は入れない)
        for p in parties:
            for n in (p["name_kana"], p["name"], *p["store_names"]):
                if len(k := normalize(n)) >= PREFIX_MIN:
                    self.names[k].add(p["code"])
        self.lexicon = (learn_lexicon(parties) if lexicon is None else lexicon) if policy.latin else {}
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
            how = self._amount(payment, opened[code])
            ok = how in ("total", "fee") and not self._guarded(payment, code, opened) \
                and not self._ambiguous(payment, code, opened)
            return Result("auto" if ok else "confirm", code)
        r = Result("suspense")
        if self.level == "B2":
            r.ranked = self.rank(payment, opened)
            r.by_rule = self.prefix_proposal(payment["payer"]) or self.latin_proposal(payment["payer"])
            by_score = self.propose(r.ranked)
            r.proposal = (r.by_rule or by_score) if self.policy.rule_first else (by_score or r.by_rule)
        return r

    def _amount(self, payment: dict, opened: dict) -> str | None:
        return amount_match(payment["amount"], opened, self.policy.fees)

    def _guarded(self, payment: dict, code: str, opened: dict) -> bool:
        if self.policy.guard == "none":
            return False
        name = fold_voiced(normalize(payment["payer"]))
        if max(similarity(name, k) for k in self.official[code]) >= GUARD_SIM:
            return False
        return self.policy.guard == "strict" or any(
            c != code and self._amount(payment, o) in ("total", "fee") for c, o in opened.items())

    def _ambiguous(self, payment: dict, code: str, opened: dict) -> bool:
        if self.policy.homonym == "none":
            return False
        same = (self.reading[self.kana[code]] | self.normal.get(normalize(payment["payer"]), set())) - {code}
        if self.policy.homonym == "always":
            return bool(same)
        return any(self._amount(payment, opened[c]) in ("total", "fee") for c in same)

    def prefix_proposal(self, payer: str) -> str | None:
        if self.policy.prefix == "none":
            return None
        n = normalize(payer)
        codes = set()
        for cut in range(PREFIX_MIN, len(n)):
            codes |= self.names.get(n[:cut], set())
        if self.policy.prefix == "both" and len(n) >= PREFIX_MIN + 1:
            for k, cs in self.names.items():
                if len(k) > len(n) and k.startswith(n):
                    codes |= cs
        return next(iter(codes)) if len(codes) == 1 else None

    def latin_proposal(self, payer: str) -> str | None:
        kana = to_kana(normalize(payer), self.lexicon)
        codes = self.names.get(kana, set()) if kana else set()
        return next(iter(codes)) if len(codes) == 1 else None

    def features(self, payment: dict, opened: dict) -> list[tuple]:
        """候補ごとの (請求先, 名義の類似度, 金額一致, 組み合わせ一致, 期日が近い)。"""
        name = fold_voiced(normalize(payment["payer"]))
        hits = Counter(c for g in _grams(name) for c in self.grams.get(g, ()))
        near = {c for c, _ in sorted(hits.items(), key=lambda x: (-x[1], x[0]))[:60]}
        amounts = {c: self._amount(payment, o) for c, o in opened.items()}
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
    scored = [(round(s + w.total * t + w.combo * m + w.due * d, 6), c, s) for c, s, t, m, d in feats]
    return sorted(scored, key=lambda x: (-x[0], x[1]))[:TOP_K]


def propose(ranked: list, w: Weights) -> str | None:
    if not ranked or ranked[0][0] < w.tau or ranked[0][2] < w.min_sim:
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
