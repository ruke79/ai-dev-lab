#!/usr/bin/env python3
"""段階 4 — 変異: 測定に使ったソースに既知の欠陥を 1 つずつ入れ、どのテストが気づくかを数える。

    python experiments/03-spec-recovery/tools/mutate.py BASE OUT

BASE は `git archive <測定時のコミット> domain-rag experiments/03-spec-recovery/stage3` を展開したフォルダー。
比べるのは、元からあるテスト(domain-rag/tests)と、段階 3 で被験モデルが書いたテスト(stage3/B-0x、816 個)。
「気づいた」= 変異を入れる前は通っていたテストが、変異を入れると落ちる(または fixture のエラーになる)。
環境変数: PYTHON(テストを実行する python) · MUT_DB(postgresql://…/rag_mut — 末尾に _0.._3 を付けたデータベースを使う。あらかじめ作っておく) · WORKERS(4)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue

PY = os.environ.get("PYTHON", sys.executable)
DB = os.environ.get("MUT_DB", "postgresql://postgres:postgres@127.0.0.1:5432/rag_mut")
WORKERS = int(os.environ.get("WORKERS", "4"))
RUNS = ["B-01", "B-02", "B-03", "B-04", "B-05"]
D = "domain-rag/domain_rag/"

# (id, ファイル, 置き換える前, 置き換えたあと, 入れた欠陥)
MUTANTS = [
    ("M01", D + "purchase.py", 'raise PurchaseError(409, "ALREADY_OWNED")', "pass",
     "所有済みの商品をもう一度買える"),
    ("M02", D + "purchase.py", 'if p is None or p[0] != "active":', "if p is None:",
     "停止 · 退会済みのプレイヤーが購入できる"),
    ("M03", D + "purchase.py", 'SELLABLE = ("game", "dlc")', 'SELLABLE = ("game", "dlc", "subscription", "currency")',
     "サブスクリプション · ウォレットチャージをこの API で買える"),
    ("M04", D + "purchase.py", "UPDATE player.transactions SET status = %s WHERE id = %s AND status = 'pending'\"",
     "UPDATE player.transactions SET status = %s WHERE id = %s\"",
     "確定済みの決済にも結果を書き込む(pending かどうかを見ない)"),
    ("M05", D + "purchase.py", "        return tx\n    return settle(pool, tx.id, outcome == \"approved\")",
     "        return settle(pool, tx.id, False)\n    return settle(pool, tx.id, outcome == \"approved\")",
     "ゲートウェイが応答しないとき、pending のままにせず failed にする"),
    ("M06", D + "purchase.py", "UPDATE player.entitlements SET revoked_at = now() WHERE transaction_id = %s AND revoked_at IS NULL",
     "DELETE FROM player.entitlements WHERE transaction_id = %s",
     "返金で所有権の行を削除する(revoked_at を埋めない)"),
    ("M07", D + "purchase.py", '    if tx.status != "completed":\n        raise PurchaseError(409, "NOT_REFUNDABLE")', "",
     "completed でない決済も返金できる"),
    ("M08", D + "purchase.py", "        raise GatewayUnavailable() from e\n    with pool.connection() as conn:",
     "        pass\n    with pool.connection() as conn:",
     "ゲートウェイで返金できなくても、DB は返金済みにする"),
    ("M09", D + "player_app.py", "if tx is None or tx.player_id != player_id:", "if tx is None:",
     "他人の決済を照会 · confirm できる"),
    ("M10", D + "player_app.py", " WHERE id = %s AND status IN ('open', 'reviewing')\",", " WHERE id = %s\",",
     "判定済みの通報をもう一度判定できる"),
    ("M11", D + "player_app.py", "        if not set(spec.roles) & set(roles_from_header(user_role)):\n            raise HTTPException(status_code=403)\n", "",
     "定型照会がロールを確かめない"),
    ("M12", D + "player_app.py", "rows[:MAX_ROWS]", "rows",
     "定型照会の結果を 50 行で切らない"),
    ("M13", D + "sql/player/002_rag_views.sql", "\n WHERE r.status IN ('actioned', 'dismissed');", ";",
     "未処理の通報も判定事例として公開する"),
    ("M14", D + "sql/player/003_purchase.sql",
     "CREATE UNIQUE INDEX entitlements_one_active ON player.entitlements (player_id, store_item_id) WHERE revoked_at IS NULL;", "",
     "有効な所有権は 1 つ、という DB の制約をなくす"),
    ("M15", D + "sql/player_service_role.sql", "GRANT UPDATE (status) ON player.transactions TO player_service;",
     "GRANT UPDATE ON player.transactions TO player_service;",
     "サービスのアカウントが決済の金額も書き換えられる"),
    ("M16", D + "review.py", "        if report[\"status\"] not in OPEN:\n            raise AlreadyDecided()\n", "",
     "判定済みの通報にも提案を作る"),
    ("M17", D + "review.py", "        if precedents:                                  # 事例がなければ基準がない — 提案しない",
     "        if True:",
     "判定事例がなくてもモデルに提案させる"),
    ("M18", D + "review.py", "        if resolution not in RESOLUTIONS:\n            return None\n", "",
     "モデルが一覧にない措置を返しても受け付ける"),
    ("M19", D + "review.py", "agreed = (suggested_decision = %s AND suggested_resolution IS NOT DISTINCT FROM %s)", "agreed = (suggested_decision = %s OR %s IS NULL)",
     "一致の判定を、措置を見ずに決める"),
    ("M20", D + "review.py", "<通報>\\n理由の分類: {report['reason']}", "<通報>\\n被通報者: {report['reported']}\\n理由の分類: {report['reason']}",
     "モデルへの入力に被通報者の名前を入れる"),
]


def junit(xml: Path) -> dict[str, str]:
    out = {}
    for case in ET.parse(xml).getroot().iter("testcase"):
        tags = {c.tag for c in case}
        out[case.get("name")] = "error" if "error" in tags else "fail" if "failure" in tags else "skip" if "skipped" in tags else "pass"
    return out


def run_all(tree: Path, base: Path, work: Path, db: str) -> dict[str, str]:
    """tree(domain-rag を含む)のソースに対して、元のテストとモデルのテストを全部実行する。"""
    env = {**os.environ, "DR_TEST_DB_URL": db}
    res: dict[str, str] = {}
    xml = work / "orig.xml"
    subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", "tests"], cwd=tree / "domain-rag", env=env,
                   capture_output=True, text=True)
    for name, o in (junit(xml) if xml.exists() else {}).items():
        res[f"orig:{name}"] = o
    s3 = base / "experiments" / "03-spec-recovery" / "stage3"
    for run in RUNS:
        d = work / run
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(s3 / run, d, ignore=shutil.ignore_patterns("*.jsonl", "__pycache__"))
        for name in ("conftest.py", "fakes.py"):
            shutil.copy(s3 / "harness" / name, d / name)
        xml = work / f"{run}.xml"
        subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", *sorted(str(p) for p in d.glob("test_rules_*.py"))],
                       cwd=d, env={**env, "PYTHONPATH": f"{tree / 'domain-rag'}{os.pathsep}{d}"}, capture_output=True, text=True)
        for name, o in (junit(xml) if xml.exists() else {}).items():
            m = re.fullmatch(r"test_rule_(\d+)", name)
            if m:
                res[f"{run}:{m.group(1)}"] = o
    return res


def main(base: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    trees = out / "trees"
    shutil.rmtree(trees, ignore_errors=True)
    jobs = [("BASE", None, None, None, "変異なし")] + MUTANTS
    for mid, file, old, new, _ in jobs:
        t = trees / mid
        shutil.copytree(base / "domain-rag", t / "domain-rag", ignore=shutil.ignore_patterns("__pycache__"))
        if file:
            p = t / file
            text = p.read_text(encoding="utf-8")
            if text.count(old) != 1:
                sys.exit(f"⛔ {mid}: 置き換える文字列が {text.count(old)} 回ある(1 回でなければならない) — {file}")
            p.write_text(text.replace(old, new), encoding="utf-8")
    dbs: Queue = Queue()
    for i in range(WORKERS):
        dbs.put(f"{DB}_{i}")

    def job(j):
        mid = j[0]
        db = dbs.get()
        try:
            work = out / "work" / mid
            work.mkdir(parents=True, exist_ok=True)
            r = run_all(trees / mid, base, work, db)
            print(mid, {o: sum(1 for v in r.values() if v == o) for o in ("pass", "fail", "error", "skip")}, flush=True)
            return mid, r
        finally:
            dbs.put(db)

    with ThreadPoolExecutor(WORKERS) as ex:
        results = dict(ex.map(job, jobs))
    baseline = results.pop("BASE")
    rows = []
    for mid, file, _, _, desc in MUTANTS:
        r = results[mid]
        killed = sorted(k for k, v in baseline.items() if v == "pass" and r.get(k, "error") in ("fail", "error"))
        rows.append({"id": mid, "file": file, "defect": desc,
                     "orig": [k[5:] for k in killed if k.startswith("orig:")],
                     "model": {run: [int(k.split(":")[1]) for k in killed if k.startswith(run + ":")] for run in RUNS}})
    summary = {"baseline": {o: sum(1 for v in baseline.values() if v == o) for o in ("pass", "fail", "error", "skip")},
               "baseline_orig_tests": sum(1 for k in baseline if k.startswith("orig:")),
               "baseline_model_tests": sum(1 for k in baseline if not k.startswith("orig:")), "mutants": rows}
    (out / "mutation.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    shutil.rmtree(out / "work", ignore_errors=True)
    shutil.rmtree(trees, ignore_errors=True)
    print("→", out / "mutation.json")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
