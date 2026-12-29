#!/usr/bin/env python3
"""段階 3 — 復元した規則をテストに変えて検証する。

    prepare RUN DIR      被験モデルに渡す作業フォルダーを作る(対象のソース · 土台 · その実行の復元 · プロンプト)
    collect RUN DIR      DIR/out のテストと notes を stage3/<RUN>/ に写し、こちらでテストを実行して結果を判定する
    report               stage3/*/results.jsonl と段階 2 の採点を突き合わせて集計する
    recheck LABEL        記録済みのテストをいまのソースで再実行し、結果が変わったものを stage3/recheck-<LABEL>.json に書く

結果はモデルの申告(notes.jsonl)ではなく、collect が自分で実行した結果で決める:
  confirmed = テストが通った · refuted = テストが落ちた · untestable = skip · missing = テストがない · error = 収集や fixture のエラー
環境変数: DR_TEST_DB_URL(捨ててよいデータベース) · PYTHON(テストを実行する python)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
S3 = HERE / "stage3"


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def prepare(run: str, out: Path) -> None:
    if out.exists():
        sys.exit(f"⛔ すでにある: {out}")
    (out / "out").mkdir(parents=True)
    shutil.copytree(ROOT / "domain-rag" / "domain_rag", out / "domain_rag", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("conftest.py", "fakes.py", "HARNESS.md", "test_harness_sanity.py"):
        shutil.copy(S3 / "harness" / name, out / name)
    shutil.copy(HERE / "runs" / run / "recovered.jsonl", out / "recovered.jsonl")
    (out / "PROMPT.md").write_text("".join((HERE / "prompts" / "to-tests.md").read_text(encoding="utf-8").splitlines(keepends=True)[1:]),
                                   encoding="utf-8")
    print(f"{run} → {out}")


def collect(run: str, work: Path) -> None:
    dest = S3 / run
    dest.mkdir(parents=True, exist_ok=True)
    for f in dest.glob("test_rules_*.py"):
        f.unlink()
    tests = sorted((work / "out").glob("test_rules_*.py"))
    if not tests:
        sys.exit("⛔ テストがない")
    for f in tests:
        shutil.copy(f, dest / f.name)
    for f in sorted((work / "out").glob("*.py")):       # テストが使う補助モジュール(モデルが書いたもの。名前は実行ごとに違う)
        if not f.name.startswith("test_") and f.name not in ("conftest.py", "fakes.py"):
            shutil.copy(f, dest / f.name)
    if (work / "out" / "notes.jsonl").exists():
        shutil.copy(work / "out" / "notes.jsonl", dest / "notes.jsonl")
    # こちらの環境で実行する: 土台はリポジトリのもの、対象のソースはリポジトリの domain-rag。
    for name in ("conftest.py", "fakes.py"):
        shutil.copy(S3 / "harness" / name, dest / name)
    xml = dest / "junit.xml"
    env = {**os.environ, "PYTHONPATH": f"{ROOT / 'domain-rag'}{os.pathsep}{dest}"}
    p = subprocess.run([os.environ.get("PYTHON", sys.executable), "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}",
                        *[str(dest / f.name) for f in tests]], cwd=dest, env=env, capture_output=True, text=True)
    print(p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr[-500:])
    outcome: dict[int, str] = {}
    for case in ET.parse(xml).getroot().iter("testcase"):
        m = re.fullmatch(r"test_rule_(\d+)", case.get("name", ""))
        if not m:
            continue
        n = int(m.group(1))
        tags = {child.tag for child in case}
        outcome[n] = ("error" if "error" in tags else "refuted" if "failure" in tags else "untestable" if "skipped" in tags else "confirmed")
    for name in ("conftest.py", "fakes.py", "junit.xml"):
        (dest / name).unlink()
    claimed = {x["n"]: x for x in load(dest / "notes.jsonl")} if (dest / "notes.jsonl").exists() else {}
    want = {"pass": "confirmed", "fail": "refuted", "skip": "untestable"}
    rows, mismatch = [], 0
    for r in load(HERE / "runs" / run / "recovered.jsonl"):
        n = r["n"]
        got = outcome.get(n, "missing")
        c = claimed.get(n, {})
        if c and want.get(c.get("status")) != got:
            mismatch += 1
        rows.append({"n": n, "outcome": got, "claimed": c.get("status"), "note": c.get("note", "")})
    (dest / "results.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")
    print(run, dict(Counter(x["outcome"] for x in rows)), f"· 申告と実行結果の食い違い {mismatch} 件")


def run_tests(dest: Path) -> dict[int, str]:
    """dest のテストを、リポジトリのいまのソースに対して実行する。"""
    tests = sorted(dest.glob("test_rules_*.py"))
    for name in ("conftest.py", "fakes.py"):
        shutil.copy(S3 / "harness" / name, dest / name)
    xml = dest / "junit.xml"
    env = {**os.environ, "PYTHONPATH": f"{ROOT / 'domain-rag'}{os.pathsep}{dest}"}
    subprocess.run([os.environ.get("PYTHON", sys.executable), "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}",
                    *[str(t) for t in tests]], cwd=dest, env=env, capture_output=True, text=True)
    outcome: dict[int, str] = {}
    for case in ET.parse(xml).getroot().iter("testcase"):
        m = re.fullmatch(r"test_rule_(\d+)", case.get("name", ""))
        if m:
            tags = {child.tag for child in case}
            outcome[int(m.group(1))] = ("error" if "error" in tags else "refuted" if "failure" in tags
                                        else "untestable" if "skipped" in tags else "confirmed")
    for name in ("conftest.py", "fakes.py", "junit.xml"):
        (dest / name).unlink()
    shutil.rmtree(dest / "__pycache__", ignore_errors=True)
    return outcome


def recheck(label: str) -> None:
    """記録済みのテストを、いまのソースでもう一度実行し、結果が変わったものを stage3/recheck-<label>.json に書く。
    results.jsonl(測定時の結果)は書き換えない。"""
    flips, totals = [], Counter()
    for d in sorted(p for p in S3.iterdir() if (p / "results.jsonl").exists()):
        now = run_tests(d)
        rules = {r["n"]: r["rule"] for r in load(HERE / "runs" / d.name / "recovered.jsonl")}
        for x in load(d / "results.jsonl"):
            after = now.get(x["n"], "missing")
            totals[after] += 1
            if after != x["outcome"]:
                flips.append({"run": d.name, "n": x["n"], "before": x["outcome"], "after": after, "rule": rules[x["n"]]})
    out = S3 / f"recheck-{label}.json"
    out.write_text(json.dumps({"label": label, "totals": dict(totals), "changed": flips}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(dict(totals), f"· 変わったもの {len(flips)} 件 → {out}")
    for f in flips:
        print(f"  {f['run']} n={f['n']}: {f['before']} → {f['after']}  {f['rule'][:90]}")


def report() -> None:
    mapping = {v: k for k, v in json.loads((HERE / "grading" / "mapping.json").read_text(encoding="utf-8")).items()}
    total: Counter = Counter()
    print("| 実行 | 判定(段階 2) | confirmed | refuted | untestable | missing · error |")
    print("|---|---|---|---|---|---|")
    for d in sorted(p for p in S3.iterdir() if (p / "results.jsonl").exists()):
        grades = {g["n"]: g["verdict"] for g in load(HERE / "grading" / f"{mapping[d.name]}.grades.jsonl")}
        by: dict[str, Counter] = {}
        for x in load(d / "results.jsonl"):
            by.setdefault(grades[x["n"]], Counter())[x["outcome"]] += 1
            total[(grades[x["n"]], x["outcome"])] += 1
        for verdict in ("match", "partial", "extra", "wrong", "vague"):
            c = by.get(verdict)
            if c:
                print(f"| {d.name} | {verdict} | {c['confirmed']} | {c['refuted']} | {c['untestable']} | {c['missing'] + c['error']} |")
    print("\n合計:", {f"{v}/{o}": n for (v, o), n in sorted(total.items())})


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) == 3 and a[0] == "prepare":
        prepare(a[1], Path(a[2]))
    elif len(a) == 3 and a[0] == "collect":
        collect(a[1], Path(a[2]))
    elif len(a) == 2 and a[0] == "recheck":
        recheck(a[1])
    elif a == ["report"]:
        report()
    else:
        sys.exit(__doc__)
