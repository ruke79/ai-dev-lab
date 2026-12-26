#!/usr/bin/env python3
"""被験モデルに渡すソースを作る — 仕様を語っている部分(コメント · docstring)を取り除いた写しを書き出す。

    python experiments/03-spec-recovery/tools/strip.py OUT_DIR            コメント · docstring を除く(条件 B)
    python experiments/03-spec-recovery/tools/strip.py OUT_DIR --keep     そのまま写す(条件 A)

写すのは対象範囲(TARGETS)だけ。設計ドキュメント · README · RUNBOOK · テスト · サンプルデータ · git の履歴は写さない。
Python は ast で読み直して書き出すので、整形(改行 · 引用符)は元と変わる。文字列リテラル(エラーコード · SQL)は残る —
それはコードの振る舞いの一部であり、仕様書のないシステムにも残っているものだから。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "domain-rag" / "domain_rag"
# 対象範囲: プレイヤー/サービスドメインの業務規則を持つファイル。検索 · インデックス(RAG の配管)は範囲外。
TARGETS = ["purchase.py", "player.py", "player_app.py", "lookups.py", "review.py", "review_app.py", "payment_sandbox.py",
           "sql/player/001_player_domain.sql", "sql/player/002_rag_views.sql", "sql/player/003_purchase.sql",
           "sql/review/001_review.sql", "sql/player_service_role.sql",
           "sources.toml"]      # どのソースを誰が閲覧できるか(通報事例は CS だけ)— 権限の規則がここにしかない


def strip_python(text: str) -> str:
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree) + "\n"       # ast はコメントを持たない — 書き出すと消える


def strip_sql(text: str) -> str:
    out = []
    for line in text.splitlines():
        cut, quoted = len(line), False
        for i, ch in enumerate(line):
            if ch == "'":
                quoted = not quoted
            elif ch == "-" and not quoted and line[i:i + 2] == "--":
                cut = i
                break
        kept = line[:cut].rstrip()
        if kept or not line.strip():
            out.append(kept)
    return "\n".join(out).strip("\n") + "\n"


def strip_toml(text: str) -> str:
    return strip_sql(text.replace("#", "--"))        # 行の # コメントを SQL の -- と同じ手順で落とす(sources.toml の値に # · -- はない)


def main(argv: list[str]) -> int:
    if not argv:
        sys.exit(__doc__)
    out, keep = Path(argv[0]), "--keep" in argv
    before = after = 0
    for rel in TARGETS:
        text = (SRC / rel).read_text(encoding="utf-8")
        new = text if keep else (strip_python(text) if rel.endswith(".py") else strip_toml(text) if rel.endswith(".toml") else strip_sql(text))
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_text(new, encoding="utf-8")
        before, after = before + len(text), after + len(new)
        print(f"{rel:<40} {len(text.splitlines()):>4} 行 → {len(new.splitlines()):>4} 行")
    print(f"合計 {before} 文字 → {after} 文字({100 * after // before}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
