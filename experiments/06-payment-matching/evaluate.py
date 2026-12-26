#!/usr/bin/env python3
"""B0 / B1 / B2 を合成データで測る。外部パッケージなし。

  python3 evaluate.py tune   開発用データで B2 の重みとしきい値を条件ごとに決める → weights.json
  python3 evaluate.py run    評価用データで測る → results/run.json, results/tables.md
"""
from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from itertools import product
from pathlib import Path

import gen
from rules import TOP_K, Matcher, Weights, propose, rank_features

HERE = Path(__file__).parent
MIN_PRECISION = 0.90   # 提案の正答率の条件(設計書 5.3 の G3 と同じ値)
# 名義とマスタの情報だけでは請求先を推測できない原因。LLM でも名義からは解けない
UNKNOWABLE = {"tradename_unknown", "representative"}
LEARN = {"学習なし": None, "1回で有効": 1, "2回で有効": 2}


def simulate(data: dict, level: str, weights: Weights, alias_after, *, keep_features=False) -> list[dict]:
    """入金を到着順に処理する。仮受金は人が正しく解決し、名義を登録するものとする。"""
    m, rows = Matcher(data["parties"], level, weights, alias_after), []
    homonym = {c for cs in m.exact.values() if len(cs) > 1 for c in cs}
    for month in data["months"]:
        for p in month["payments"]:
            r, t = m.match(p, month["open"]), p["truth"]
            row = {"no": p["payment_no"], "outcome": r.outcome, "code": r.code, "truth": t["code"], "cause": t["cause"],
                   "kind": t["kind"], "ranked": [c for _, c in r.ranked], "proposal": r.proposal,
                   "homonym": t["code"] in homonym}
            if r.outcome == "suspense":
                if keep_features:
                    row["features"] = m.features(p, month["open"])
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


def summarize(rows: list[dict]) -> dict:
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
    return out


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
    else:
        sys.exit("使い方: evaluate.py tune|run")
