#!/usr/bin/env python3
"""ローカルのモデル(Ollama)で段階 1(復元)を実行する — GPU のあるマシンで、自分の端末から実行する。

    python3 experiments/03-spec-recovery/tools/run_ollama.py MODEL [回数=5]

        SPLIT=1 python3 …/run_ollama.py MODEL [回数=5]        ソースを 5 組に分けて渡す

    例: python3 experiments/03-spec-recovery/tools/run_ollama.py gemma4:12b
        OLLAMA_URL=http://GPU-HOST:11434 python3 … gemma4:12b 3

条件 B(コメントなし)のソース 13 ファイルを 1 回のリクエストで渡し、prompts/recover.md 版 1 で規則を書かせる。
出力は extra/local/<モデル名>/B-0N.jsonl(書式どおりに読めた行)と B-0N.raw.txt(モデルの出力そのまま)、RUNS.json(所要時間 · トークン数)。
ソースは `git show <コミット>:…` で測定時のもの(SOURCE_COMMIT、既定 1c7b03b)を使う — 欠陥を直す前のコード。
環境変数: OLLAMA_URL(http://localhost:11434) · NUM_CTX(65536 — 入力は約 2.5 万トークン、残りが思考と出力の分。足りないと黙って切り詰められる) ·
          NUM_PREDICT(32768 — 出力の上限。同じ文を繰り返して止まらないときの歯止め) · THINK(空 = モデルの既定、0 / 1) · SOURCE_COMMIT · TIMEOUT_S(3600)
乱数の種は実行番号と同じ(1, 2, …)。RUNS.json は 1 回ごとに書くので、途中で止めても終わった分は残る。
SPLIT=1 なら、ソースを下の GROUPS の 5 組に分けて 1 組ずつ渡し、5 つの出力をつなげて 1 回分とする。プロンプトの文は同じ。
出力は extra/local/<モデル名>-split/ の S-0N.jsonl(各行の part がどの組か)と S-0N.<組>.raw.txt。1 組でも失敗した回は .jsonl を書かない。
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
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
NUM_CTX = int(os.environ.get("NUM_CTX", "65536"))
NUM_PREDICT = int(os.environ.get("NUM_PREDICT", "32768"))
THINK = os.environ.get("THINK", "")
COMMIT = os.environ.get("SOURCE_COMMIT", "1c7b03b")
TIMEOUT = float(os.environ.get("TIMEOUT_S", "3600"))
SPLIT = os.environ.get("SPLIT", "") == "1"
# 分け方: アプリごとに、そのアプリと import している実装 · SQL は制約と権限 / 公開するビュー。測定を始めたら変えない。
GROUPS = {
    "lookup": ["player_app.py", "lookups.py"],
    "purchase": ["player_app.py", "purchase.py", "payment_sandbox.py", "sql/player/003_purchase.sql"],
    "review": ["review_app.py", "review.py", "lookups.py", "sql/review/001_review.sql"],
    "schema": ["sql/player/001_player_domain.sql", "sql/player/003_purchase.sql", "sql/player_service_role.sql"],
    "publish": ["sql/player/001_player_domain.sql", "sql/player/002_rag_views.sql", "sources.toml", "player.py"],
}
KINDS = {"state", "invariant", "authz", "idempotency", "failure", "exposure", "audit"}


def sources() -> dict[str, str]:
    """測定時のソースを取り出し、strip.py(同じコミットのもの)でコメントを除き、ファイル名 → 行番号を付けた本文にする。"""
    with tempfile.TemporaryDirectory() as tmp:
        tar = subprocess.run(["git", "-C", str(ROOT), "archive", COMMIT, "domain-rag/domain_rag", "experiments/03-spec-recovery/tools/strip.py"],
                             check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", tmp], input=tar, check=True)
        out = Path(tmp) / "out"
        subprocess.run([sys.executable, str(Path(tmp) / "experiments/03-spec-recovery/tools/strip.py"), str(out)], check=True, capture_output=True)
        files = {}
        for f in sorted(p for p in out.rglob("*") if p.is_file()):
            lines = f.read_text(encoding="utf-8").splitlines()
            body = "\n".join(f"{i:>4}\t{line}" for i, line in enumerate(lines, 1))
            name = str(f.relative_to(out))
            files[name] = f"<file name=\"{name}\">\n{body}\n</file>"
        return files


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


def ask(model: str, message: str, seed: int, raw: Path) -> tuple[list[dict], dict]:
    """1 回のリクエスト。(読めた規則, 記録)。失敗したら記録に error が入る。"""
    req = {"model": model, "stream": False, "messages": [{"role": "user", "content": message}],
           "options": {"num_ctx": NUM_CTX, "num_predict": NUM_PREDICT, "seed": seed}}
    if THINK:
        req["think"] = THINK == "1"
    rows: list[dict] = []
    entry: dict = {}
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{URL}/api/chat", data=json.dumps(req).encode(),
                                                           headers={"Content-Type": "application/json"}), timeout=TIMEOUT) as resp:
            r = json.load(resp)
    except urllib.error.HTTPError as e:
        entry["error"] = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}"
    except (OSError, ValueError) as e:
        entry["error"] = f"{type(e).__name__}: {e}"
    else:
        text = r["message"].get("content") or ""
        rows = parse(text)
        raw.write_text(text, encoding="utf-8")
        entry |= {"rules": len(rows), "prompt_tokens": r.get("prompt_eval_count"), "output_tokens": r.get("eval_count"),
                  "thinking_chars": len(r["message"].get("thinking") or ""), "done_reason": r.get("done_reason")}
        warnings = []
        if (r.get("prompt_eval_count") or 0) + (r.get("eval_count") or 0) >= NUM_CTX - 64:
            warnings.append("num_ctx に達した — 切り詰められた可能性が高い")
        if r.get("done_reason") == "length":
            warnings.append("出力が上限で切れた")
        unread = sum(1 for x in text.splitlines() if x.strip().startswith("{")) - len(rows)
        if unread or not rows:
            warnings.append(f"規則が 0 件か、書式どおりに読めない出力がある(raw.txt を見る。行頭が {{ で読めない行: {unread})")
        if warnings:
            entry["warning"] = " / ".join(warnings)
    entry["seconds"] = round(time.time() - t)
    return rows, entry


def main(model: str, runs: int) -> None:
    prompt = "".join((HERE / "prompts" / "recover.md").read_text(encoding="utf-8").splitlines(keepends=True)[2:])
    files = sources()
    if set(files) != {f for g in GROUPS.values() for f in g}:
        sys.exit(f"⛔ GROUPS とソースのファイルが合わない: {sorted(set(files) ^ {f for g in GROUPS.values() for f in g})}")
    groups = GROUPS if SPLIT else {"": sorted(files, key=Path)}
    messages = {g: f"{prompt}\n\n以下がフォルダーの中身です(各行の先頭は行番号)。\n\n" + "\n\n".join(files[f] for f in names)
                for g, names in groups.items()}
    out = HERE / "extra" / "local" / (re.sub(r"[^A-Za-z0-9._-]", "_", model) + ("-split" if SPLIT else ""))
    out.mkdir(parents=True, exist_ok=True)
    chars = {g: len(m) for g, m in messages.items()} if SPLIT else len(messages[""])
    head = {"model": model, "num_ctx": NUM_CTX, "num_predict": NUM_PREDICT, "think": THINK or "モデルの既定",
            "source_commit": COMMIT, "prompt": "recover.md 版 1", "input_chars": chars}
    if SPLIT:
        head["groups"] = GROUPS
    log = []
    print(f"モデル {model} · {runs} 回 × {len(messages)} リクエスト · 入力 {chars} 文字 · num_ctx {NUM_CTX} · {URL}")
    for i in range(1, runs + 1):
        run = f"{'S' if SPLIT else 'B'}-{i:02d}"
        rows, parts = [], []
        for g, message in messages.items():
            got, entry = ask(model, message, i, out / (f"{run}.{g}.raw.txt" if g else f"{run}.raw.txt"))
            rows += [x | {"part": g} for x in got] if g else got
            entry = {"run": run} | ({"part": g} if g else {}) | entry
            parts.append(entry)
            print(" ", entry, flush=True)
        failed = [e for e in parts if "error" in e]
        result = out / f"{run}.jsonl"
        if failed:
            result.unlink(missing_ok=True)      # 前の実行の結果が残ると、この回の分と取り違える
        else:
            result.write_text("".join(json.dumps(x | {"n": n}, ensure_ascii=False) + "\n" for n, x in enumerate(rows, 1)), encoding="utf-8")
        if SPLIT:
            log.append({"run": run, "rules": len(rows), "failed": [e["part"] for e in failed], "seconds": sum(e["seconds"] for e in parts), "parts": parts})
            print(f"  = {run} 合計 {len(rows)} 件 · {log[-1]['seconds']} 秒" + (f" · 失敗: {log[-1]['failed']}" if failed else ""), flush=True)
        else:
            log += parts
        (out / "RUNS.json").write_text(json.dumps(head | {"runs": log}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("→", out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5)
