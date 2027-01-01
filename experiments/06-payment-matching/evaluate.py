#!/usr/bin/env python3
"""B0 / B1 / B2 を合成データで測る。外部パッケージなし。

  python3 evaluate.py tune    開発用データで B2 の重みとしきい値を条件ごとに決める → weights.json
  python3 evaluate.py run     1 回目の測定(v1 のルール、eval) → results/run.json, results/tables.md
  python3 evaluate.py tune2   v2 のしきい値を dev + eval で決める → weights-v2.json
  python3 evaluate.py run2    2 回目の測定(v1 と v2 を eval2 で比べる) → results/run2.json, results/tables2.md
  python3 evaluate.py run3    3 回目の測定(v2 と v3 を eval3 で比べる) → results/run3.json, results/tables3.md
  python3 evaluate.py tune4   v4t のしきい値を dev · eval · eval2 · eval3 で決める → weights-v4.json
  python3 evaluate.py run4    4 回目の測定(v3 · v4 · v4t を eval4 で比べる) → results/run4.json, results/tables4.md
  python3 evaluate.py run5    5 回目の測定(v4 と v5 を 20 個の seed で比べる) → results/run5.json, results/tables5.md
"""
from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from itertools import product
from pathlib import Path

import gen
from rules import FEE_TABLE, TOP_K, V1, Matcher, Policy, Weights, learn_lexicon, propose, rank_features

HERE = Path(__file__).parent
MIN_PRECISION = 0.90   # 提案の正答率の条件(設計書 5.3 の G3 と同じ値)
# 名義とマスタの情報だけでは請求先を推測できない原因。LLM でも名義からは解けない
UNKNOWABLE = {"tradename_unknown", "representative"}
LEARN = {"学習なし": None, "1回で有効": 1, "2回で有効": 2}
V2 = Policy(fees=FEE_TABLE, guard="unique")   # 開発用データ(dev + eval)で選んだ
V3 = Policy(fees=FEE_TABLE, guard="unique", prefix="extend")   # v2 + 支店名つきの名義。dev + eval + eval2 で選んだ
# v3 + 英字の名義を辞書でカナに直す + 名義の規則を優先。dev · eval · eval2 · eval3 で選んだ
V4 = Policy(fees=FEE_TABLE, guard="unique", prefix="extend", latin=True, rule_first=True)
# v4 + 読みが同じ請求先のどれかも同じ金額で合うなら、人の確認に回す。dev 〜 eval4 で選んだ
V5 = replace(V4, homonym="unique")
V5_NO_GUARD = replace(V5, guard="none")     # 比較用: v2 で入れた個人名・屋号の保護を外す
V5_ALWAYS = replace(V4, homonym="always")   # 比較用: 読みが同じ請求先があれば、つねに人の確認に回す
MAX_WRONG = 0.001      # 誤消込率の条件(G1)。20 seed の合計に対する 95% 上限で判定する
TUNE_SPLITS = ("dev", "eval", "eval2", "eval3")
MIN_ABSTAIN = 0.95     # 該当なしでの棄権の条件(G4)


def simulate(data: dict, level: str, weights: Weights, alias_after, *, keep_features=False, policy: Policy = V1,
             lexicon: dict | None = None) -> list[dict]:
    """入金を到着順に処理する。仮受金は人が正しく解決し、名義を登録するものとする。"""
    m, rows = Matcher(data["parties"], level, weights, alias_after, policy, lexicon), []
    homonym = {c for cs in m.exact.values() if len(cs) > 1 for c in cs}
    for month in data["months"]:
        for p in month["payments"]:
            r, t = m.match(p, month["open"]), p["truth"]
            row = {"no": p["payment_no"], "outcome": r.outcome, "code": r.code, "truth": t["code"], "cause": t["cause"],
                   "kind": t["kind"], "ranked": [c for _, c, *_ in r.ranked], "proposal": r.proposal,
                   "homonym": t["code"] in homonym}
            if r.outcome == "suspense":
                if keep_features:
                    row["features"], row["by_rule"] = m.features(p, month["open"]), r.by_rule
                if t["code"]:
                    m.learn(p["payer"], t["code"])
            rows.append(row)
    return rows


# ---------------------------------------------------------------- 統計
def upper95(k: int, n: int) -> float:
    """誤り率の片側 95% 上限(Clopper-Pearson)。k=0 のときおよそ 3/n。"""
    if n == 0:
        return float("nan")
    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        logs = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(mid)
                + (n - i) * math.log1p(-mid) for i in range(k + 1)]
        top = max(logs)
        cdf = math.exp(top) * sum(math.exp(x - top) for x in logs)
        lo, hi = (mid, hi) if cdf > 0.05 else (lo, mid)
    return hi


def ci95(rows: list[dict], hit, *, seed=1, n=1000) -> tuple[float, float]:
    """同じ請求先の入金は独立ではないので、請求先を単位に再抽出する。"""
    by = defaultdict(list)
    for r in rows:
        by[r["truth"]].append(hit(r))
    groups = [(sum(v), len(v)) for _, v in sorted(by.items())]
    rng, stats = random.Random(seed), []
    for _ in range(n):
        s = rng.choices(groups, k=len(groups))
        stats.append(sum(a for a, _ in s) / sum(b for _, b in s))
    stats.sort()
    return stats[int(n * 0.025)], stats[int(n * 0.975) - 1]


def rate(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def summarize(rows: list[dict], compare_with: list[dict] | None = None) -> dict:
    by = {o: [r for r in rows if r["outcome"] == o] for o in ("auto", "confirm", "suspense")}
    wrong = [r for r in by["auto"] if r["code"] != r["truth"]]
    out = {"payments": len(rows), "auto": len(by["auto"]), "auto_rate": rate(len(by["auto"]), len(rows)),
           "auto_wrong": len(wrong), "auto_wrong_upper95": round(upper95(len(wrong), len(by["auto"])), 5),
           "auto_wrong_causes": dict(Counter(r["cause"] for r in wrong)),
           "confirm": len(by["confirm"]), "confirm_wrong_party": sum(r["code"] != r["truth"] for r in by["confirm"]),
           "suspense": len(by["suspense"]), "suspense_causes": dict(Counter(r["cause"] for r in by["suspense"]).most_common())}
    s = by["suspense"]
    if any(r["ranked"] for r in s):
        ans, none = [r for r in s if r["truth"]], [r for r in s if not r["truth"]]
        top1, cov = (lambda r: r["ranked"][:1] == [r["truth"]]), (lambda r: r["truth"] in r["ranked"])
        prop = [r for r in s if r["proposal"]]
        good = sum(r["proposal"] == r["truth"] for r in prop)
        miss = [r for r in ans if not top1(r)]
        kinds = Counter("候補に入っていない" if not cov(r) else "名義からは推測できない" if r["cause"] in UNKNOWABLE
                        else "同じ名義の別会社" if r["cause"] == "exact" else "LLMで減らせる可能性がある" for r in miss)
        out["b2"] = {
            "answerable": len(ans), "none": len(none),
            "top1": rate(sum(map(top1, ans)), len(ans)), "top1_ci95": [round(x, 4) for x in ci95(ans, top1)],
            "coverage": rate(sum(map(cov, ans)), len(ans)), "coverage_ci95": [round(x, 4) for x in ci95(ans, cov)],
            "proposals": len(prop), "proposal_precision": rate(good, len(prop)),
            "investigation_free": rate(good, len(s)),
            "abstain_on_none": rate(sum(r["proposal"] is None for r in none), len(none)),
            "top1_misses": dict(kinds), "llm_headroom": rate(kinds["LLMで減らせる可能性がある"], len(ans)),
            "headroom_causes": dict(Counter(r["cause"] for r in miss if cov(r) and r["cause"] not in UNKNOWABLE | {"exact"})),
            "by_cause": {c: {"n": len(x), "top1": rate(sum(map(top1, x)), len(x)), "coverage": rate(sum(map(cov, x)), len(x)),
                             "proposed_correct": rate(sum(r["proposal"] == r["truth"] for r in x), len(x))}
                         for c in sorted({r["cause"] for r in ans}) for x in [[r for r in ans if r["cause"] == c]]}}
    if compare_with:
        out["vs_v1"] = paired(compare_with, rows)
    return out


def paired(a: list[dict], b: list[dict]) -> dict:
    """同じ入金を 2 つのルールで処理した結果の差(b − a)。仮受金は両方で同じ入金になる。"""
    A = {r["no"]: r for r in a if r["outcome"] == "suspense"}
    B = {r["no"]: r for r in b if r["outcome"] == "suspense"}
    assert A.keys() == B.keys()
    rows = [{"truth": A[n]["truth"] or n, "a": A[n]["proposal"] is not None and A[n]["proposal"] == A[n]["truth"],
             "b": B[n]["proposal"] is not None and B[n]["proposal"] == B[n]["truth"]} for n in sorted(A)]
    by = defaultdict(list)
    for r in rows:
        by[r["truth"]].append(r["b"] - r["a"])
    groups = [(sum(v), len(v)) for _, v in sorted(by.items())]
    rng, stats = random.Random(1), []
    for _ in range(1000):
        s = rng.choices(groups, k=len(groups))
        stats.append(sum(x for x, _ in s) / sum(n for _, n in s))
    stats.sort()
    return {"investigation_free_diff": round(sum(r["b"] - r["a"] for r in rows) / len(rows), 4),
            "ci95": [round(stats[24], 4), round(stats[974], 4)],
            "gained": sum(r["b"] and not r["a"] for r in rows), "lost": sum(r["a"] and not r["b"] for r in rows)}


# ---------------------------------------------------------------- 調整(開発用データだけ)
def tune(scenario: str) -> dict:
    data = gen.generate("dev", scenario)
    rows = [r for r in simulate(data, "B2", Weights(), 1, keep_features=True) if r["outcome"] == "suspense"]
    best = None
    for t, c, d in product((0.2, 0.4, 0.6, 0.8, 1.0, 1.2, 1.5), (0.0, 0.1, 0.2, 0.3), (0.0, 0.05, 0.1, 0.15, 0.2, 0.3)):
        w = Weights(total=t, combo=c, due=d)
        hit = sum(rank_features(r["features"], w)[0][1] == r["truth"] for r in rows if r["truth"] and r["features"])
        if best is None or hit > best[0]:
            best = (hit, w)
    base, ranked = best[1], [(rank_features(r["features"], best[1]), r["truth"]) for r in rows]
    choice = None
    for tau, mg in product([x / 20 for x in range(8, 50)], (0.0, 0.02, 0.05, 0.1, 0.15, 0.2)):
        w = Weights(base.total, base.combo, base.due, tau, mg)
        got = [(propose(r, w), t) for r, t in ranked]
        n, ok = sum(p is not None for p, _ in got), sum(p is not None and p == t for p, t in got)
        if n and ok / n >= MIN_PRECISION and (choice is None or ok > choice[0]):
            choice = (ok, n, w)
    ok, n, w = choice
    print(f"[{scenario}] 開発用の仮受金 {len(rows)} 件(正解あり {sum(t is not None for _, t in ranked)}): 1位の正解 {best[0]} 件 / 提案 {n} 件中 {ok} 件が正解")
    print(w)
    return asdict(w)


# ---------------------------------------------------------------- 測定
def pct(x, d=1):
    return "—" if x is None else f"{x * 100:.{d}f}%"


def tables(res: dict) -> str:
    L = [f"# 条件: {res['scenario']}", "", f"評価用データ {res['payments']:,} 件(請求先 {res['parties']:,} 社、合成)。", "",
         "## 段階ごとの比較", "", "| 名義の学習 | 段階 | 自動消込 | 誤消込 | 誤消込率の95%上限 | 金額の確認 | 仮受金 |", "|---|---|---|---|---|---|---|"]
    for learn, by in res["runs"].items():
        for lv, r in by.items():
            if lv != "B2":
                L.append(f"| {learn} | {lv} | {r['auto']:,} ({pct(r['auto_rate'])}) | {r['auto_wrong']} | {pct(r['auto_wrong_upper95'], 2)} "
                         f"| {r['confirm']:,} | {r['suspense']:,} |")
    L += ["", "B2 は仮受金に候補を出すだけなので、自動消込と誤消込の件数は B1 と同じ。", "", "## B2 — 仮受金に対する候補の提示", "",
          f"| 名義の学習 | 仮受金(正解あり / 該当なし) | 1位が正解 | 上位{TOP_K}件に正解 | 提案の正答率 | 調査不要率 | 該当なしでの棄権 | LLMで減らせる上限 |",
          "|---|---|---|---|---|---|---|---|"]
    for learn, by in res["runs"].items():
        b = by["B2"]["b2"]
        L.append(f"| {learn} | {b['answerable']} / {b['none']} | {pct(b['top1'])} ({pct(b['top1_ci95'][0])}〜{pct(b['top1_ci95'][1])}) "
                 f"| {pct(b['coverage'])} | {pct(b['proposal_precision'])} ({b['proposals']}件) | {pct(b['investigation_free'])} "
                 f"| {pct(b['abstain_on_none'])} | +{b['llm_headroom'] * 100:.1f}pt |")
    b = res["runs"]["1回で有効"]["B2"]["b2"]
    L += ["", "## 原因ごとの内訳(1回で有効)", "", f"| 原因 | 件数 | 1位が正解 | 上位{TOP_K}件に正解 | 正しく提案 |", "|---|---|---|---|---|"]
    L += [f"| {c} | {x['n']} | {pct(x['top1'])} | {pct(x['coverage'])} | {pct(x['proposed_correct'])} |" for c, x in b["by_cause"].items()]
    L += ["", "1位が不正解だったものの内訳:", ""] + [f"- {k}: {v} 件" for k, v in sorted(b["top1_misses"].items(), key=lambda x: -x[1])]
    return "\n".join(L) + "\n"


def tune2(scenario: str) -> dict:
    """v2 のしきい値。dev と eval の両方で G3・G4 を満たす組み合わせのうち、正しい提案がもっとも多いもの。"""
    base = json.loads((HERE / "weights.json").read_text())[scenario]
    w0 = Weights(base["total"], base["combo"], base["due"])
    sets = []
    for split in ("dev", "eval"):
        rows = [r for r in simulate(gen.generate(split, scenario), "B2", w0, 1, keep_features=True, policy=V2)
                if r["outcome"] == "suspense"]
        sets.append([(rank_features(r["features"], w0), r["truth"]) for r in rows])
    choice = None
    for tau, mg, ms in product([x / 20 for x in range(8, 44)], (0.0, 0.05, 0.1, 0.2), (0.0, 0.3, 0.4, 0.5, 0.6, 0.7)):
        w = Weights(w0.total, w0.combo, w0.due, tau, mg, ms)
        ok_all, feasible = 0, True
        for ranked in sets:
            got = [(propose(r, w), t) for r, t in ranked]
            n, ok = sum(p is not None for p, _ in got), sum(p is not None and p == t for p, t in got)
            none = [p for p, t in got if t is None]
            if not n or ok / n < MIN_PRECISION + 0.02 or sum(p is None for p in none) / len(none) < MIN_ABSTAIN + 0.01:
                feasible = False
                break
            ok_all += ok
        if feasible and (choice is None or ok_all > choice[0]):
            choice = (ok_all, w)
    if choice is None:
        sys.exit(f"[{scenario}] 条件を満たすしきい値がない")
    print(f"[{scenario}] dev + eval で正しい提案 {choice[0]} 件: {choice[1]}")
    return asdict(choice[1])


def tune4(scenario: str) -> dict:
    """v4t のしきい値。見たことのある 4 つのデータすべてで、正答率 92% 以上・棄権 97% 以上になるもの。

    3 回目の測定で、棄権の余裕 1 ポイントでは足りなかった(hard で 94.4%)ので、2 ポイントに広げる。
    """
    base = json.loads((HERE / "weights.json").read_text())[scenario]
    w0 = Weights(base["total"], base["combo"], base["due"])
    with ProcessPoolExecutor() as ex:
        sets = list(ex.map(_tune_rows, [(s, scenario) for s in TUNE_SPLITS]))
    choice = None
    for tau, mg, ms in product([x / 20 for x in range(8, 44)], (0.0, 0.05, 0.1, 0.2), (0.0, 0.3, 0.4, 0.5, 0.6, 0.7)):
        w = Weights(w0.total, w0.combo, w0.due, tau, mg, ms)
        ok_all, feasible = 0, True
        for rows in sets:
            got = [(b or propose(r, w), t) for r, b, t in rows]
            n, ok = sum(p is not None for p, _ in got), sum(p is not None and p == t for p, t in got)
            none = [p for p, t in got if t is None]
            if not n or ok / n < MIN_PRECISION + 0.02 or sum(p is None for p in none) / len(none) < MIN_ABSTAIN + 0.02:
                feasible = False
                break
            ok_all += ok
        if feasible and (choice is None or ok_all > choice[0]):
            choice = (ok_all, w)
    if choice is None:
        sys.exit(f"[{scenario}] 条件を満たすしきい値がない")
    print(f"[{scenario}] {' + '.join(TUNE_SPLITS)} で正しい提案 {choice[0]} 件: {choice[1]}")
    return asdict(choice[1])


def _tune_rows(job):
    split, scenario = job
    base = json.loads((HERE / "weights.json").read_text())[scenario]
    w0 = Weights(base["total"], base["combo"], base["due"])
    return [(rank_features(r["features"], w0), r["by_rule"], r["truth"])
            for r in simulate(gen.generate(split, scenario), "B2", w0, 1, keep_features=True, policy=V4)
            if r["outcome"] == "suspense"]


def withheld(rows: list[dict], n: int) -> dict:
    """提案を控えたもののうち、1 位は正解だった入金。「提案してよいか」を別の手段で確かめられれば取り戻せる分。"""
    held = [r for r in rows if r["outcome"] == "suspense" and r["truth"] and not r["proposal"] and r["ranked"][:1] == [r["truth"]]]
    # exact は「同じ名義の別会社」で仮受金になったもの。名義を見ても区別できないので除く
    name_based = sum(r["cause"] not in UNKNOWABLE | {"exact"} for r in held)
    return {"total": len(held), "name_based": name_based, "name_based_rate": rate(name_based, n),
            "causes": dict(Counter(r["cause"] for r in held).most_common())}


def _one2(job: tuple[str, str]) -> dict:
    scenario, learn = job
    data = gen.generate("eval2", scenario)
    w1 = Weights(**json.loads((HERE / "weights.json").read_text())[scenario])
    w2 = Weights(**json.loads((HERE / "weights-v2.json").read_text())[scenario])
    old = simulate(data, "B2", w1, LEARN[learn])
    new = simulate(data, "B2", w2, LEARN[learn], policy=V2)
    out = {"parties": len(data["parties"]), "payments": len(old), "v1": summarize(old), "v2": summarize(new, old)}
    out["v2"]["withheld_correct"] = withheld(new, out["v2"]["suspense"])
    return out


def _one3(job: tuple[str, str]) -> dict:
    scenario, learn = job
    data = gen.generate("eval3", scenario)
    w = Weights(**json.loads((HERE / "weights-v2.json").read_text())[scenario])   # しきい値は v2 のまま
    old = simulate(data, "B2", w, LEARN[learn], policy=V2)
    new = simulate(data, "B2", w, LEARN[learn], policy=V3)
    out = {"parties": len(data["parties"]), "payments": len(old), "v2": summarize(old), "v3": summarize(new, old)}
    for v, rows in (("v2", old), ("v3", new)):
        out[v]["withheld_correct"] = withheld(rows, out[v]["suspense"])
    return out


VARIANTS4 = {"v3": "3 回目のルール", "v4": "v3 + 辞書 + 名義の規則を優先(しきい値は v2 のまま)",
             "v4 辞書半分": "v4 で、辞書の語を半分だけ使う", "v4t": "v4 + しきい値の決め直し"}


def _one4(job: tuple[str, str]) -> dict:
    scenario, learn = job
    data = gen.generate("eval4", scenario)
    w2 = Weights(**json.loads((HERE / "weights-v2.json").read_text())[scenario])
    w4 = Weights(**json.loads((HERE / "weights-v4.json").read_text())[scenario])
    lex = learn_lexicon(data["parties"])
    half = dict(random.Random(1).sample(sorted(lex.items()), len(lex) // 2))
    runs = {"v3": simulate(data, "B2", w2, LEARN[learn], policy=V3),
            "v4": simulate(data, "B2", w2, LEARN[learn], policy=V4),
            "v4 辞書半分": simulate(data, "B2", w2, LEARN[learn], policy=V4, lexicon=half),
            "v4t": simulate(data, "B2", w4, LEARN[learn], policy=V4)}
    out = {"parties": len(data["parties"]), "payments": len(runs["v3"]), "lexicon_words": len(lex)}
    for v, rows in runs.items():
        out[v] = summarize(rows, runs["v3"] if v != "v3" else None)
        out[v]["withheld_correct"] = withheld(rows, out[v]["suspense"])
    out["v4t"]["vs_v4"] = paired(runs["v4"], runs["v4t"])
    return out


def measure4() -> list[dict]:
    return _measure(_one4, "eval4")


def tables4(res: list[dict]) -> str:
    L = ["`evaluate.py run4` が書き出したもの。手で直さない。", "", "どれも同じ入金(eval4)で測る。", ""]
    L += [f"- {v}: {d}" for v, d in VARIANTS4.items()] + [""]
    for r in res:
        one = r["runs"]["1回で有効"]
        L += [f"# 条件: {r['scenario']}", "",
              f"入金 {one['payments']:,} 件(請求先 {one['parties']:,} 社、合成)。請求先マスタから作った辞書は {one['lexicon_words']} 語。", "",
              "| 名義の学習 | ルール | 仮受金 | 提案の正答率 | 調査不要率 | 該当なしでの棄権 | 控えたが正しく、名義から確かめられる分 | 英字の名義を正しく提案 |",
              "|---|---|---|---|---|---|---|---|"]
        for ln, x in r["runs"].items():
            for v in VARIANTS4:
                s, b, h = x[v], x[v]["b2"], x[v]["withheld_correct"]
                lat = b["by_cause"].get("latin", {"n": 0, "proposed_correct": float("nan")})
                L.append(f"| {ln} | {v} | {s['suspense']:,} | {pct(b['proposal_precision'])} ({b['proposals']}件) | {pct(b['investigation_free'])} "
                         f"| {pct(b['abstain_on_none'])} | {h['name_based']} 件 ({pct(h['name_based_rate'])}) | {pct(lat['proposed_correct'])} ({lat['n']}件中) |")
        L += ["", "調査不要率の差(同じ入金どうし):", ""]
        for ln, x in r["runs"].items():
            for label, d in (("v4 − v3", x["v4"]["vs_v1"]), ("v4 辞書半分 − v3", x["v4 辞書半分"]["vs_v1"]), ("v4t − v4", x["v4t"]["vs_v4"])):
                L.append(f"- {ln}、{label}: {d['investigation_free_diff'] * 100:+.1f}pt (95% 信頼区間 {d['ci95'][0] * 100:+.1f}〜{d['ci95'][1] * 100:+.1f}) — "
                         f"正しい提案が増えた {d['gained']} 件 / 減った {d['lost']} 件")
        L += ["", "v4t で残った「控えたが正しく、名義から確かめられる分」の原因(1回で有効): "
              + "、".join(f"{k} {v} 件" for k, v in one["v4t"]["withheld_correct"]["causes"].items() if k not in UNKNOWABLE | {"exact"}), "",
              "誤消込(1回で有効): " + "、".join(f"{v} {one[v]['auto_wrong']} 件 / {one[v]['auto']:,}" for v in VARIANTS4), ""]
    return "\n".join(L) + "\n"


VARIANTS5 = {"v4": "4 回目のルール", "v5": "v4 + 読みが同じ請求先も同じ金額で合うなら確認に回す",
             "つねに確認": "v4 + 読みが同じ請求先があれば、金額によらず確認に回す(比較用)",
             "保護なし": "v5 から、v2 で入れた個人名・屋号の保護を外す(比較用)"}


def _one5(job: tuple[str, str, str]) -> dict:
    scenario, learn, split = job
    data = gen.generate(split, scenario)
    w = Weights(**json.loads((HERE / "weights-v2.json").read_text())[scenario])
    # 候補の提示(B2)は自動消込の判定を変えないので、v5 の分だけを計算する
    runs = {"v4": simulate(data, "B1", w, LEARN[learn], policy=V4), "v5": simulate(data, "B2", w, LEARN[learn], policy=V5),
            "つねに確認": simulate(data, "B1", w, LEARN[learn], policy=V5_ALWAYS),
            "保護なし": simulate(data, "B1", w, LEARN[learn], policy=V5_NO_GUARD)}
    out = {"split": split, "payments": len(runs["v4"])}
    for v, rows in runs.items():
        auto = [r for r in rows if r["outcome"] == "auto"]
        wrong = [r for r in auto if r["code"] != r["truth"]]
        out[v] = {"auto": len(auto), "wrong": len(wrong), "causes": dict(sorted(Counter(r["cause"] for r in wrong).items()))}
    s = [r for r in runs["v5"] if r["outcome"] == "suspense"]
    prop, none = [r for r in s if r["proposal"]], [r for r in s if not r["truth"]]
    out["proposals"] = {"suspense": len(s), "made": len(prop), "correct": sum(r["proposal"] == r["truth"] for r in prop),
                        "none": len(none), "abstained": sum(r["proposal"] is None for r in none)}
    return out


def measure5() -> list[dict]:
    jobs = list(product(gen.SCENARIOS, LEARN, gen.EVAL5))
    with ProcessPoolExecutor() as ex:
        done = dict(zip(jobs, ex.map(_one5, jobs)))
    return [{"scenario": sc, "generator_version": gen.VERSION, "runs": {ln: [done[sc, ln, s] for s in gen.EVAL5] for ln in LEARN}}
            for sc in gen.SCENARIOS]


def pooled_upper95(seeds: list[tuple[int, int]]) -> float:
    """(誤り, 件数) を seed ごとに並べたものの、合計の誤り率の片側 95% 上限。

    1 件ずつ独立とみなした上限と、seed を単位に再抽出した上限の大きい方。同じ請求先の誤りは毎月繰り返すので、前者だけでは甘い。
    """
    k, n = sum(a for a, _ in seeds), sum(b for _, b in seeds)
    rng, stats = random.Random(1), []
    for _ in range(4000):
        s = rng.choices(seeds, k=len(seeds))
        stats.append(sum(a for a, _ in s) / sum(b for _, b in s))
    return max(upper95(k, n), sorted(stats)[int(4000 * 0.95)])


def tables5(res: list[dict]) -> str:
    L = ["`evaluate.py run5` が書き出したもの。手で直さない。", "", f"どれも同じ入金(seed {len(gen.EVAL5)} 個、各 1,900 社)で測る。", ""]
    L += [f"- {v}: {d}" for v, d in VARIANTS5.items()] + [""]
    for r in res:
        L += [f"# 条件: {r['scenario']}", "", "## 誤消込", "",
              "| 名義の学習 | ルール | 自動消込 | 誤消込 | 誤消込率 | 95% 上限 | 0.1% 以下か | seed ごとの件数 | 原因 |", "|---|---|---|---|---|---|---|---|---|"]
        for ln, xs in r["runs"].items():
            for v in VARIANTS5:
                seeds = [(x[v]["wrong"], x[v]["auto"]) for x in xs]
                k, n, up = sum(a for a, _ in seeds), sum(b for _, b in seeds), pooled_upper95(seeds)
                dist = "、".join(f"{c}件×{m}" for c, m in sorted(Counter(a for a, _ in seeds).items()))
                causes = sum((Counter(x[v]["causes"]) for x in xs), Counter())
                L.append(f"| {ln} | {v} | {n:,} | {k} | {pct(k / n, 3)} | {pct(up, 3)} | {'満たす' if up <= MAX_WRONG else '**満たさない**'} | {dist} "
                         f"| {'、'.join(f'{c} {m}' for c, m in causes.most_common()) or '—'} |")
        L += ["", "## 提案(v5。v4 と同じ)", "",
              "| 名義の学習 | 提案の正答率(最小〜最大) | 90% 以上の seed | 該当なしでの棄権(最小〜最大) | 95% 以上の seed | 調査不要率(最小〜最大) |", "|---|---|---|---|---|---|"]
        for ln, xs in r["runs"].items():
            p = [x["proposals"] for x in xs]
            row = [f"| {ln} "]
            for a, b, floor in (("correct", "made", MIN_PRECISION), ("abstained", "none", MIN_ABSTAIN), ("correct", "suspense", None)):
                rates = [y[a] / y[b] for y in p]
                row.append(f"| {pct(sum(y[a] for y in p) / sum(y[b] for y in p))} ({pct(min(rates))}〜{pct(max(rates))}) ")
                if floor:
                    row.append(f"| {sum(x >= floor for x in rates)} / {len(rates)} ")
            L.append("".join(row) + "|")
        L.append("")
    return "\n".join(L) + "\n"


def _measure(fn, split: str) -> list[dict]:
    jobs = list(product(gen.SCENARIOS, LEARN))
    with ProcessPoolExecutor() as ex:
        done = dict(zip(jobs, ex.map(fn, jobs)))
    return [{"scenario": sc, "generator_version": gen.VERSION, "split": split,
             "runs": {ln: done[sc, ln] for ln in LEARN}} for sc in gen.SCENARIOS]


def measure2() -> list[dict]:
    return _measure(_one2, "eval2")


def measure3() -> list[dict]:
    return _measure(_one3, "eval3")


HEAD2 = ["`evaluate.py run2` が書き出したもの。手で直さない。", "",
         "v1 = 1 回目の測定のルール、v2 = 手数料表による判定 + 名義の類似度の下限 + 自動消込の保護。どちらも同じ入金(eval2)で測る。", ""]
HEAD3 = ["`evaluate.py run3` が書き出したもの。手で直さない。", "",
         "v2 = 2 回目の測定のルール、v3 = v2 + 支店名つきの名義(商号 + 何か)の提案。どちらも同じ入金(eval3)で測る。", ""]


def tables2(res: list[dict], head=HEAD2, a="v1", b="v2") -> str:
    L = list(head)
    for r in res:
        one = r["runs"]["1回で有効"]
        L += [f"# 条件: {r['scenario']}", "", f"入金 {one['payments']:,} 件(請求先 {one['parties']:,} 社、合成)。", "",
              "| 名義の学習 | ルール | 自動消込 | 誤消込 | 95%上限 | 金額の確認 | 仮受金 | 1位が正解 | 提案の正答率 | 調査不要率 | 該当なしでの棄権 | LLMで減らせる上限 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for ln, x in r["runs"].items():
            for v in (a, b):
                s, b2 = x[v], x[v]["b2"]
                L.append(f"| {ln} | {v} | {s['auto']:,} ({pct(s['auto_rate'])}) | {s['auto_wrong']} | {pct(s['auto_wrong_upper95'], 2)} | {s['confirm']:,} "
                         f"| {s['suspense']:,} | {pct(b2['top1'])} | {pct(b2['proposal_precision'])} ({b2['proposals']}件) | {pct(b2['investigation_free'])} "
                         f"| {pct(b2['abstain_on_none'])} | +{b2['llm_headroom'] * 100:.1f}pt |")
        L += ["", f"調査不要率の差({b} − {a}、同じ入金どうし):", ""]
        for ln, x in r["runs"].items():
            d = x[b]["vs_v1"]
            L.append(f"- {ln}: {d['investigation_free_diff'] * 100:+.1f}pt (95% 信頼区間 {d['ci95'][0] * 100:+.1f}〜{d['ci95'][1] * 100:+.1f}) — "
                     f"{b} だけが正しく提案 {d['gained']} 件 / {a} だけが正しく提案 {d['lost']} 件")
        L += ["", f"{b} が提案を控えたが、1 位は正解だった入金(名義から確かめられるもの / 全体):", ""]
        for ln, x in r["runs"].items():
            h = x[b]["withheld_correct"]
            L.append(f"- {ln}: {h['name_based']} / {h['total']} 件 — 名義から確かめられる分は仮受金の {pct(h['name_based_rate'])}")
        b2 = one[b]["b2"]
        L += ["", f"{b} の原因ごとの内訳(1回で有効):", "", f"| 原因 | 件数 | 1位が正解 | 上位{TOP_K}件に正解 | 正しく提案 |", "|---|---|---|---|---|"]
        L += [f"| {c} | {v['n']} | {pct(v['top1'])} | {pct(v['coverage'])} | {pct(v['proposed_correct'])} |" for c, v in b2["by_cause"].items()]
        L += ["", "1位が不正解だったものの内訳: " + "、".join(f"{k} {v} 件" for k, v in sorted(b2["top1_misses"].items(), key=lambda x: -x[1])), ""]
    return "\n".join(L) + "\n"


def _one(job: tuple[str, str, str]) -> dict:
    scenario, learn, level = job
    w = Weights(**json.loads((HERE / "weights.json").read_text())[scenario])
    return summarize(simulate(gen.generate("eval", scenario), level, w, LEARN[learn]))


def measure_all() -> list[dict]:
    jobs = list(product(gen.SCENARIOS, LEARN, ("B2", "B1", "B0")))
    with ProcessPoolExecutor() as ex:
        done = dict(zip(jobs, ex.map(_one, jobs)))
    weights, out = json.loads((HERE / "weights.json").read_text()), []
    for sc in gen.SCENARIOS:
        data = gen.generate("eval", sc)
        out.append({"scenario": sc, "generator_version": gen.VERSION, "weights": weights[sc], "parties": len(data["parties"]),
                    "payments": sum(len(m["payments"]) for m in data["months"]),
                    "runs": {ln: {lv: done[sc, ln, lv] for lv in ("B0", "B1", "B2")} for ln in LEARN}})
    return out


def run() -> None:
    res = measure_all()
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results/run.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    (HERE / "results/tables.md").write_text("`evaluate.py run` が書き出したもの。手で直さない。\n\n" + "\n".join(map(tables, res)))


if __name__ == "__main__":
    if sys.argv[1:] == ["tune"]:
        (HERE / "weights.json").write_text(json.dumps({s: tune(s) for s in gen.SCENARIOS}, indent=2) + "\n")
    elif sys.argv[1:] == ["run"]:
        run()
        print((HERE / "results/tables.md").read_text())
    elif sys.argv[1:] == ["tune2"]:
        (HERE / "weights-v2.json").write_text(json.dumps({s: tune2(s) for s in gen.SCENARIOS}, indent=2) + "\n")
    elif sys.argv[1:] == ["run2"]:
        (HERE / "results/run2.json").write_text(json.dumps(measure2(), ensure_ascii=False, indent=1) + "\n")
        (HERE / "results/tables2.md").write_text(tables2(json.loads((HERE / "results/run2.json").read_text())))
        print((HERE / "results/tables2.md").read_text())
    elif sys.argv[1:] == ["run3"]:
        (HERE / "results/run3.json").write_text(json.dumps(measure3(), ensure_ascii=False, indent=1) + "\n")
        (HERE / "results/tables3.md").write_text(tables2(json.loads((HERE / "results/run3.json").read_text()), HEAD3, "v2", "v3"))
        print((HERE / "results/tables3.md").read_text())
    elif sys.argv[1:] == ["run4"]:
        (HERE / "results/run4.json").write_text(json.dumps(measure4(), ensure_ascii=False, indent=1) + "\n")
        (HERE / "results/tables4.md").write_text(tables4(json.loads((HERE / "results/run4.json").read_text())))
        print((HERE / "results/tables4.md").read_text())
    elif sys.argv[1:] == ["run5"]:
        (HERE / "results/run5.json").write_text(json.dumps(measure5(), ensure_ascii=False, indent=1) + "\n")
        (HERE / "results/tables5.md").write_text(tables5(json.loads((HERE / "results/run5.json").read_text())))
        print((HERE / "results/tables5.md").read_text())
    elif sys.argv[1:] == ["tune4"]:
        (HERE / "weights-v4.json").write_text(json.dumps({s: tune4(s) for s in gen.SCENARIOS}, indent=2) + "\n")
    else:
        sys.exit("使い方: evaluate.py tune|run|tune2|run2|run3|tune4|run4|run5")
