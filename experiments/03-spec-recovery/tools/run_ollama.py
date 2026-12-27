#!/usr/bin/env python3
"""ローカルのモデル(Ollama)で段階 1(復元)を実行する — GPU のあるマシンで、自分の端末から実行する。

    python3 experiments/03-spec-recovery/tools/run_ollama.py MODEL [回数=5]

    例: python3 experiments/03-spec-recovery/tools/run_ollama.py qwen3:14b
        OLLAMA_URL=http://GPU-HOST:11434 python3 … gemma3:12b 3

条件 B(コメントなし)のソース 13 ファイルを 1 回のリクエストで渡し、prompts/recover.md 版 1 で規則を書かせる。
出力は extra/local/<モデル名>/B-0N.jsonl(書式どおりに読めた行)と B-0N.raw.txt(モデルの出力そのまま)、RUNS.json(所要時間 · トークン数)。
ソースは `git show <コミット>:…` で測定時のもの(SOURCE_COMMIT、既定 1c7b03b)を使う — 欠陥を直す前のコード。
環境変数: OLLAMA_URL(http://localhost:11434) · NUM_CTX(40960 — 入力は約 2.5 万トークン。足りないと黙って切り詰められる) · SOURCE_COMMIT · TIMEOUT_S(1800)
採点はこのスクリプトではしない(結果をコミットして、クラウド側で段階 2 と同じ手順で採点する)。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
NUM_CTX = int(os.environ.get("NUM_CTX", "40960"))
COMMIT = os.environ.get("SOURCE_COMMIT", "1c7b03b")
TIMEOUT = float(os.environ.get("TIMEOUT_S", "1800"))
KINDS = {"state", "invariant", "authz", "idempotency", "failure", "exposure", "audit"}


def sources() -> str:
    """測定時のソースを取り出し、strip.py(同じコミットのもの)でコメントを除き、行番号を付けて 1 つの文字列にする。"""
    with tempfile.TemporaryDirectory() as tmp:
        tar = subprocess.run(["git", "-C", str(ROOT), "archive", COMMIT, "domain-rag/domain_rag", "experiments/03-spec-recovery/tools/strip.py"],
                             check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", tmp], input=tar, check=True)
        out = Path(tmp) / "out"
        subprocess.run([sys.executable, str(Path(tmp) / "experiments/03-spec-recovery/tools/strip.py"), str(out)], check=True, capture_output=True)
        parts = []
        for f in sorted(p for p in out.rglob("*") if p.is_file()):
            lines = f.read_text(encoding="utf-8").splitlines()
            body = "\n".join(f"{i:>4}\t{line}" for i, line in enumerate(lines, 1))
            parts.append(f"<file name=\"{f.relative_to(out)}\">\n{body}\n</file>")
        return "\n\n".join(parts)


def parse(text: str) -> list[dict]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)       # 思考を出力するモデルの分を除く
    rows = []
    for line in text.splitlines():
        line = line.strip().rstrip(",")
        if not line.startswith("{"):
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r.get("rule"), str) and isinstance(r.get("where"), list):
            rows.append({"n": len(rows) + 1, "kind": r.get("kind") if r.get("kind") in KINDS else "invariant", "rule": r["rule"],
                         "where": [str(w) for w in r["where"]], "confidence": "low" if r.get("confidence") == "low" else "high"})
    return rows


def main(model: str, runs: int) -> None:
    prompt = "".join((HERE / "prompts" / "recover.md").read_text(encoding="utf-8").splitlines(keepends=True)[2:])
    src = sources()
    message = f"{prompt}\n\n以下がフォルダーの中身です(各行の先頭は行番号)。\n\n{src}"
    out = HERE / "extra" / "local" / re.sub(r"[^A-Za-z0-9._-]", "_", model)
    out.mkdir(parents=True, exist_ok=True)
    log = []
    print(f"モデル {model} · 入力 {len(message):,} 文字 · num_ctx {NUM_CTX} · {URL}")
    for i in range(1, runs + 1):
        body = json.dumps({"model": model, "stream": False, "messages": [{"role": "user", "content": message}],
                           "options": {"num_ctx": NUM_CTX}}).encode()
        t = time.time()
        with urllib.request.urlopen(urllib.request.Request(f"{URL}/api/chat", data=body, headers={"Content-Type": "application/json"}),
                                    timeout=TIMEOUT) as resp:
            r = json.load(resp)
        text = r["message"]["content"]
        rows = parse(text)
        (out / f"B-{i:02d}.raw.txt").write_text(text, encoding="utf-8")
        (out / f"B-{i:02d}.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")
        entry = {"run": f"B-{i:02d}", "rules": len(rows), "seconds": round(time.time() - t), "prompt_tokens": r.get("prompt_eval_count"),
                 "output_tokens": r.get("eval_count")}
        if (r.get("prompt_eval_count") or 0) >= NUM_CTX - 64:
            entry["warning"] = "入力が num_ctx に達している — 切り詰められた可能性が高い。NUM_CTX を上げてやり直す"
        log.append(entry)
        print(" ", entry)
    (out / "RUNS.json").write_text(json.dumps({"model": model, "num_ctx": NUM_CTX, "source_commit": COMMIT, "prompt": "recover.md 版 1",
                                               "input_chars": len(message), "runs": log}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("→", out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5)
