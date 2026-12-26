#!/usr/bin/env python3
"""規則の台帳の検査と、確認用シートの生成。

    python experiments/03-spec-recovery/tools/ledger.py check [FILE]    形式 · 重複 · 根拠の実在(ファイル、テスト関数)を検査する
    python experiments/03-spec-recovery/tools/ledger.py sheet [FILE]    設計者が 1 件ずつ確認するための Markdown を key/review-sheet.md に書く
    python experiments/03-spec-recovery/tools/ledger.py summary [FILE]  kind · tier ごとの件数

FILE の既定は key/rules.jsonl(確定版)。なければ key/rules.draft.jsonl(下書き)。
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
KINDS = {"state", "invariant", "authz", "idempotency", "failure", "exposure", "audit"}
TIERS = {"local", "cross", "absent"}
REVIEWS = {"未確認", "採用", "修正", "削除"}


def default_file() -> Path:
    final = HERE / "key" / "rules.jsonl"
    return final if final.exists() else HERE / "key" / "rules.draft.jsonl"


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def check(rows: list[dict]) -> list[str]:
    errors, seen = [], set()
    for r in rows:
        rid = r.get("id", "?")
        if not re.fullmatch(r"[A-Z]+-\d{2}", rid) or rid in seen:
            errors.append(f"{rid}: id の形式が違うか、重複している")
        seen.add(rid)
        if r.get("kind") not in KINDS:
            errors.append(f"{rid}: kind は {sorted(KINDS)} のいずれか")
        if r.get("tier") not in TIERS:
            errors.append(f"{rid}: tier は {sorted(TIERS)} のいずれか")
        if r.get("review") not in REVIEWS:
            errors.append(f"{rid}: review は {sorted(REVIEWS)} のいずれか")
        if not isinstance(r.get("rule"), str) or len(r["rule"]) < 10:
            errors.append(f"{rid}: rule が短すぎる")
        if not r.get("origin"):
            errors.append(f"{rid}: origin がない")
        if (r.get("tier") == "absent") != (r.get("absent_from") in ("design", "ops")):
            errors.append(f"{rid}: absent には absent_from(design または ops)が必要で、それ以外には付けない")
        evidence = r.get("evidence", [])
        if (r.get("tier") == "absent") != (not evidence):
            errors.append(f"{rid}: absent は根拠のコードを持たず、それ以外は 1 つ以上持つ")
        for e in evidence:
            path, _, symbol = e.partition("::")
            f = ROOT / path
            if not f.is_file():
                errors.append(f"{rid}: 根拠のファイルがない — {path}")
            elif symbol and not re.search(rf"^def {re.escape(symbol)}\(", f.read_text(encoding="utf-8"), re.M):
                errors.append(f"{rid}: 根拠のテストがない — {e}")
    return errors


def short(e: str) -> str:
    path, _, symbol = e.partition("::")
    return symbol or path.removeprefix("domain-rag/domain_rag/").removeprefix("domain-rag/")


def sheet(rows: list[dict], source: Path) -> str:
    if all(r["review"] == "採用" for r in rows):
        out = [f"# 規則の台帳({source.name}、{len(rows)} 件 — 確定)", "",
               "設計者が 1 件ずつ確認して確定した台帳を、読みやすい表にしたものです(`tools/ledger.py sheet` が生成)。",
               "判断の日付と理由は各規則の ※ にあります。測定が始まったら、規則を足したり消したりしません。", ""]
    else:
        out = [f"# 規則の台帳 — 確認用シート({source.name}、{len(rows)} 件)", "",
               "下書きは AI がコード · テスト · 設計ドキュメントから作ったもので、**まだ正解ではありません**。",
               "1 件ずつ読み、`review` を `採用` · `修正`(rule を直す) · `削除` のどれかに書き換えてください。", ""]
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["id"].split("-")[0], []).append(r)
    names = {"PUR": "購入 → 所有権付与", "REF": "返金", "SCH": "スキーマの制約", "DBA": "DB アカウントの権限", "RPT": "通報の判定",
             "LKP": "定型照会", "VIEW": "RAG に公開するビュー", "REV": "通報審査アシスト", "GW": "決済ゲートウェイの契約",
             "ABS": "コードに現れない規則(設計ドキュメント · 運用手順にだけある)"}
    for g, rs in groups.items():
        out += [f"## {names.get(g, g)}({len(rs)} 件)", "", "| id | tier | kind | 規則 | 根拠 | 出どころ | 確認 |", "|---|---|---|---|---|---|---|"]
        for r in rs:
            ev = "<br>".join(short(e) for e in r["evidence"]) or "—"
            note = f"<br>※ {r['note']}" if r.get("note") else ""
            tier = r["tier"] + (f"({r['absent_from']})" if r.get("absent_from") else "")
            out.append(f"| {r['id']} | {tier} | {r['kind']} | {r['rule']}{note} | {ev} | {r['origin']} | {r['review']} |")
        out.append("")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("check", "sheet", "summary"):
        sys.exit(__doc__)
    path = Path(argv[1]) if len(argv) > 1 else default_file()
    rows = load(path)
    errors = check(rows)
    if errors:
        sys.exit("⛔ " + "\n⛔ ".join(errors))
    if argv[0] == "sheet":
        (HERE / "key" / "review-sheet.md").write_text(sheet(rows, path), encoding="utf-8")
        print(f"→ {HERE / 'key' / 'review-sheet.md'}")
    elif argv[0] == "summary":
        tiers, kinds = Counter(r["tier"] for r in rows), Counter(r["kind"] for r in rows)
        print(f"{path.name}: {len(rows)} 件 · 未確認 {sum(r['review'] == '未確認' for r in rows)}")
        print("tier:", dict(tiers), "· absent の内訳:", dict(Counter(r["absent_from"] for r in rows if r["tier"] == "absent")))
        print("kind:", dict(kinds))
        print("テストの根拠なし:", [r["id"] for r in rows if r["tier"] != "absent" and not any("::" in e for e in r["evidence"])])
    else:
        print(f"ok — {len(rows)} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
