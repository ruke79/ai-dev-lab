#!/usr/bin/env python3
"""復元された規則の採点を集計する(段階 2)。

置き場所:
  runs/<条件>-<回>/recovered.jsonl    被験モデルの出力(prompts/recover.md の書式)。条件は A または B、例: runs/B-01
  grading/<符号>.jsonl                採点者に見せる写し(条件が分からないように無作為な符号を付ける)
  grading/<符号>.grades.jsonl         人の最終判定  {"n": 1, "verdict": "match", "key": ["PUR-03"], "why": ""}
  grading/<符号>.pregrade.jsonl       下読みのモデルの判定(あれば、人の判定との一致率を出す)
  grading/mapping.json                符号 → 実行の対応(採点が終わるまで採点者は開かない)

  blind       runs/ の実行に符号を付け、grading/ に写す(すでに符号のある実行はそのまま)
  check       採点ファイルの検査 — 全件に判定があるか、key が台帳にあるか
  report      実行ごと · 条件ごとの指標を出し、results/summary.json に書く
  selftest    指標の計算を固定の例で確認

指標:
  再現率 = 台帳の規則ごとの得点(match が 1 つでもあれば 1、なければ partial で 0.5)の合計 ÷ 台帳の件数。
          主指標は「コードにある規則」(tier が local · cross)だけで計算する。absent は別に出す。
  適合率 =(match + extra + 0.5 × partial)÷ 復元された件数
  誤り   = wrong の件数と割合。confidence(high / low)ごとにも出す — モデルが自分の確信を正しく付けているかを見る。
"""
from __future__ import annotations

import json
import secrets
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
RUNS, GRADING, RESULTS = HERE / "runs", HERE / "grading", HERE / "results"
VERDICTS = ("match", "partial", "extra", "wrong", "vague")


def die(msg: str):
    sys.exit(f"⛔ {msg}")


def load(path: Path) -> list[dict]:
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError as e:
                die(f"{path}:{i} JSON ではない — {e}")
    return rows


def ledger() -> tuple[list[dict], bool]:
    """採点に使う台帳。(規則, 確定版か)。削除と判定された規則は除く。"""
    final = HERE / "key" / "rules.jsonl"
    path = final if final.exists() else HERE / "key" / "rules.draft.jsonl"
    return [r for r in load(path) if r.get("review") != "削除"], final.exists()


# ------------------------------------------------------------------ 指標
def check_grades(keys: dict[str, dict], recovered: list[dict], grades: list[dict]) -> list[str]:
    errors = []
    ns = [r.get("n") for r in recovered]
    if len(set(ns)) != len(ns):
        errors.append("復元の n が重複している")
    graded = [g.get("n") for g in grades]
    if sorted(graded, key=str) != sorted(ns, key=str):
        errors.append(f"判定のない復元、または復元にない判定がある(復元 {len(ns)} 件 · 判定 {len(graded)} 件)")
    for g in grades:
        v, ks = g.get("verdict"), g.get("key") or []
        if v not in VERDICTS:
            errors.append(f"n={g.get('n')}: verdict は {VERDICTS} のいずれか")
        if (v in ("match", "partial")) != bool(ks):
            errors.append(f"n={g.get('n')}: match · partial には key が必要で、それ以外には付けない")
        for k in ks:
            if k not in keys:
                errors.append(f"n={g.get('n')}: 台帳にない key — {k}")
        if g.get("ledger_error") and (v != "match" or not (g.get("why") or "").strip()):
            errors.append(f"n={g.get('n')}: ledger_error は match にだけ付け、why に台帳のどこが誤りかを書く")
        if v in ("extra", "wrong") and not (g.get("why") or "").strip():
            errors.append(f"n={g.get('n')}: {v} には why(確かめたソースの場所)が必要")
    return errors


def score(rules: list[dict], recovered: list[dict], grades: list[dict]) -> dict:
    keys = {r["id"]: r for r in rules}
    credit = {k: 0.0 for k in keys}
    links = 0
    for g in grades:
        for k in g.get("key") or []:
            links += 1
            credit[k] = max(credit[k], 1.0 if g["verdict"] == "match" else 0.5)

    def recall(pred) -> float | None:
        ids = [k for k, r in keys.items() if pred(r)]
        return round(sum(credit[k] for k in ids) / len(ids), 4) if ids else None

    counts = {v: sum(1 for g in grades if g["verdict"] == v) for v in VERDICTS}
    total = len(recovered)
    conf = {r["n"]: r.get("confidence", "high") for r in recovered}
    by_conf = {}
    for level in ("high", "low"):
        gs = [g for g in grades if conf.get(g["n"]) == level]
        by_conf[level] = {"n": len(gs), "wrong": sum(1 for g in gs if g["verdict"] == "wrong")}
    tiers = sorted({r["tier"] for r in rules})
    kinds = sorted({r["kind"] for r in rules})
    return {
        "recovered": total, **counts,
        "recall_in_code": recall(lambda r: r["tier"] != "absent"),
        "recall_by_tier": {t: recall(lambda r, t=t: r["tier"] == t) for t in tiers},
        # コードにない規則の内訳: design = 設計ドキュメントにだけある · ops = 運用手順にだけある
        "recall_absent": {a: recall(lambda r, a=a: r.get("absent_from") == a) for a in ("design", "ops")},
        "recall_by_kind": {k: recall(lambda r, k=k: r["kind"] == k and r["tier"] != "absent") for k in kinds},
        "precision": round((counts["match"] + counts["extra"] + 0.5 * counts["partial"]) / total, 4) if total else None,
        "wrong_rate": round(counts["wrong"] / total, 4) if total else None,
        "duplicates": links - sum(1 for c in credit.values() if c > 0),
        # 台帳のほうが誤っていて、復元のほうがコードどおりだった規則(grading-notes.md 基準 11)。match として数え、ここに別に出す。
        "ledger_errors": sorted({k for g in grades if g.get("ledger_error") for k in g.get("key") or []}),
        # 人が確認した判定の数(by が human のもの。by がなければ人の判定として扱う)。
        "human_reviewed": sum(1 for g in grades if g.get("by", "human") == "human"),
        # 作業を手伝った AI がソースと照合した判定の数(被験モデルと同じ系統 — 人の確認とは分けて数える)。
        "assistant_reviewed": sum(1 for g in grades if g.get("by") == "assistant"),
        "by_confidence": by_conf,
        "missed": sorted(k for k, c in credit.items() if c == 0 and keys[k]["tier"] != "absent"),
    }


def agreement(human: list[dict], model: list[dict], by: str = "human") -> dict:
    """確認した判定(既定は by=human)だけを、下読みの判定と比べる。"""
    m = {g["n"]: g for g in model}
    both = [(h, m[h["n"]]) for h in human if h["n"] in m and h.get("by", "human") == by]
    same = sum(1 for h, x in both if h["verdict"] == x["verdict"])
    same_key = sum(1 for h, x in both if h["verdict"] == x["verdict"] and sorted(h.get("key") or []) == sorted(x.get("key") or []))
    return {"n": len(both), "verdict_agreement": round(same / len(both), 4) if both else None,
            "verdict_and_key_agreement": round(same_key / len(both), 4) if both else None}


def spread(values: list[float]) -> dict | None:
    vs = [v for v in values if v is not None]
    return {"mean": round(statistics.fmean(vs), 4), "min": min(vs), "max": max(vs), "runs": len(vs)} if vs else None


# ------------------------------------------------------------------ コマンド
def mapping() -> dict[str, str]:
    path = GRADING / "mapping.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def blind() -> None:
    if not RUNS.is_dir():
        die(f"実行がない: {RUNS}")
    GRADING.mkdir(exist_ok=True)
    m = mapping()
    known = set(m.values())
    for run in sorted(p for p in RUNS.iterdir() if (p / "recovered.jsonl").is_file()):
        if run.name in known:
            continue
        code = secrets.token_hex(3)
        while code in m:
            code = secrets.token_hex(3)
        m[code] = run.name
        # n · rule · where だけを写す。順序はそのまま(並べ替えると where の文脈が読みにくくなる)。
        rows = [{"n": r["n"], "kind": r.get("kind"), "rule": r["rule"], "where": r.get("where", [])}
                for r in load(run / "recovered.jsonl")]
        (GRADING / f"{code}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        print(f"{code}  ← (対応は mapping.json — 採点が終わるまで開かない)")
    (GRADING / "mapping.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def graded_runs(rules: list[dict], require_all: bool):
    keys = {r["id"]: r for r in rules}
    for code, run in sorted(mapping().items(), key=lambda kv: kv[1]):
        recovered = load(RUNS / run / "recovered.jsonl")
        gfile = GRADING / f"{code}.grades.jsonl"
        if not gfile.exists():
            if require_all:
                die(f"{code}: 採点ファイルがない — {gfile.name}")
            continue
        grades = load(gfile)
        errors = check_grades(keys, recovered, grades)
        if errors:
            die(f"{code}:\n  " + "\n  ".join(errors))
        pre = GRADING / f"{code}.pregrade.jsonl"
        yield run, recovered, grades, (load(pre) if pre.exists() else None)


def report() -> None:
    rules, final = ledger()
    if not final:
        print("⚠ 台帳が下書きのまま(key/rules.jsonl がない)— この数値は結果として使えない\n")
    runs, by_cond, agree, agree_as = {}, {}, [], []
    for run, recovered, grades, pre in graded_runs(rules, require_all=False):
        s = runs[run] = score(rules, recovered, grades)
        by_cond.setdefault(run.split("-")[0], []).append(s)
        if pre:
            a = agreement(grades, pre)
            if a["n"]:
                agree.append(a)
            a = agreement(grades, pre, by="assistant")
            if a["n"]:
                agree_as.append(a)
    if not runs:
        die("採点済みの実行がない")
    print("| 実行 | 復元 | match | partial | extra | wrong | vague | 再現率(コードにある規則) | 適合率 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for run, s in runs.items():
        print(f"| {run} | {s['recovered']} | {s['match']} | {s['partial']} | {s['extra']} | {s['wrong']} | {s['vague']} |"
              f" {s['recall_in_code']} | {s['precision']} |")
    summary = {"ledger_final": final, "rules": len(rules), "runs": runs, "conditions": {}}
    print("\n| 条件 | 実行数 | 再現率 平均(最小〜最大) | local | cross | absent | 適合率 平均 | wrong 平均 |")
    print("|---|---|---|---|---|---|---|---|")
    for cond, ss in sorted(by_cond.items()):
        c = summary["conditions"][cond] = {
            "recall_in_code": spread([s["recall_in_code"] for s in ss]),
            "recall_by_tier": {t: spread([s["recall_by_tier"].get(t) for s in ss]) for t in ("local", "cross", "absent")},
            "precision": spread([s["precision"] for s in ss]), "wrong": spread([float(s["wrong"]) for s in ss])}
        r, t = c["recall_in_code"], c["recall_by_tier"]
        tier = lambda x: "-" if x is None else x["mean"]
        print(f"| {cond} | {r['runs']} | {r['mean']}({r['min']}〜{r['max']}) | {tier(t['local'])} | {tier(t['cross'])} |"
              f" {tier(t['absent'])} | {c['precision']['mean']} | {c['wrong']['mean']} |")
    if agree:
        n = sum(a["n"] for a in agree)
        summary["pregrade_agreement"] = {
            "n": n, "verdict": round(sum(a["verdict_agreement"] * a["n"] for a in agree) / n, 4),
            "verdict_and_key": round(sum(a["verdict_and_key_agreement"] * a["n"] for a in agree) / n, 4)}
        print(f"\n下読みと人の判定の一致: {summary['pregrade_agreement']}")
    summary["ledger_errors"] = sorted({k for s in runs.values() for k in s["ledger_errors"]})
    summary["human_reviewed"] = sum(s["human_reviewed"] for s in runs.values())
    summary["assistant_reviewed"] = sum(s["assistant_reviewed"] for s in runs.values())
    if agree_as:
        n = sum(a["n"] for a in agree_as)
        summary["pregrade_agreement_assistant"] = {"n": n, "verdict": round(sum(a["verdict_agreement"] * a["n"] for a in agree_as) / n, 4)}
        print(f"下読みと assistant の照合の一致: {summary['pregrade_agreement_assistant']}")
    total = sum(s["recovered"] for s in runs.values())
    print(f"\n人が確認した判定: {summary['human_reviewed']} / {total} 件 · assistant が照合: {summary['assistant_reviewed']} 件 · "
          f"下読みだけ: {total - summary['human_reviewed'] - summary['assistant_reviewed']} 件 · 台帳の誤りが見つかった規則: {summary['ledger_errors']}")
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"\n→ {RESULTS / 'summary.json'}")


def selftest() -> None:
    rules = [{"id": "A-01", "kind": "state", "tier": "local"}, {"id": "A-02", "kind": "authz", "tier": "local"},
             {"id": "A-03", "kind": "state", "tier": "cross"}, {"id": "A-04", "kind": "state", "tier": "cross"},
             {"id": "Z-01", "kind": "audit", "tier": "absent", "absent_from": "ops"}]
    recovered = [{"n": i, "rule": "r", "confidence": "low" if i in (5, 6) else "high"} for i in range(1, 7)]
    grades = [{"n": 1, "verdict": "match", "key": ["A-01"]}, {"n": 2, "verdict": "match", "key": ["A-01", "A-02"]},
              {"n": 3, "verdict": "partial", "key": ["A-03"]}, {"n": 4, "verdict": "extra", "why": "x.py:1"},
              {"n": 5, "verdict": "wrong", "why": "x.py:2"}, {"n": 6, "verdict": "vague"}]
    keys = {r["id"]: r for r in rules}
    assert check_grades(keys, recovered, grades) == []
    s = score(rules, recovered, grades)
    assert s["recall_in_code"] == 0.625, s                       # (1 + 1 + 0.5 + 0) / 4 — absent は分母に入れない
    assert s["recall_by_tier"] == {"absent": 0.0, "cross": 0.25, "local": 1.0}, s
    assert s["recall_absent"] == {"design": None, "ops": 0.0}, s
    assert s["precision"] == round((2 + 1 + 0.5) / 6, 4) and s["wrong_rate"] == round(1 / 6, 4), s
    assert s["duplicates"] == 1 and s["missed"] == ["A-04"], s    # A-01 に 2 件が当たった
    assert s["by_confidence"] == {"high": {"n": 4, "wrong": 0}, "low": {"n": 2, "wrong": 1}}, s
    assert s["recall_by_kind"] == {"audit": None, "authz": 1.0, "state": 0.5}, s
    bad = [{"n": 1, "verdict": "match"}, {"n": 2, "verdict": "extra", "key": ["A-01"]}, {"n": 3, "verdict": "match", "key": ["X-99"]},
           {"n": 4, "verdict": "wrong"}, {"n": 5, "verdict": "ok"}]
    assert len(check_grades(keys, recovered, bad)) == 7, check_grades(keys, recovered, bad)
    a = agreement(grades, [{"n": 1, "verdict": "match", "key": ["A-01"]}, {"n": 2, "verdict": "match", "key": ["A-01"]},
                           {"n": 3, "verdict": "wrong"}])
    assert a == {"n": 3, "verdict_agreement": round(2 / 3, 4), "verdict_and_key_agreement": round(1 / 3, 4)}, a
    flagged = [dict(g) for g in grades]
    flagged[0].update(ledger_error=True, why="台帳は X と書くが、コードは Y(x.py:3)")
    flagged[2]["by"] = "model"
    assert check_grades(keys, recovered, flagged) == []
    fs = score(rules, recovered, flagged)
    assert fs["ledger_errors"] == ["A-01"] and fs["human_reviewed"] == 5 and fs["recall_in_code"] == 0.625, fs
    assert fs["assistant_reviewed"] == 0 and score(rules, recovered, [dict(g, by="assistant") for g in grades])["assistant_reviewed"] == 6
    assert check_grades(keys, recovered, [dict(grades[3], ledger_error=True)] + grades[:3] + grades[4:])   # extra には付けられない
    assert agreement(flagged, [{"n": 3, "verdict": "partial", "key": ["A-03"]}])["n"] == 0                  # by=model は比べない
    assert spread([0.5, 1.0, None]) == {"mean": 0.75, "min": 0.5, "max": 1.0, "runs": 2}
    print("selftest ok")


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "blind":
        blind()
    elif cmd == "check":
        rules, _ = ledger()
        n = sum(1 for _ in graded_runs(rules, require_all=True))
        print(f"ok — {n} 実行")
    elif cmd == "report":
        report()
    elif cmd == "selftest":
        selftest()
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
