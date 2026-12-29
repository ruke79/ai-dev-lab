#!/usr/bin/env python3
"""検索(/api/rag/search)を一定の調子で送り続けながら、途中から回答(/api/rag/ask)を重ねる。実験 05 用。標準ライブラリだけ。

    BASE=http://127.0.0.1:18502 python3 load.py OUT.json 質問.jsonl

環境変数: DURATION_S(24) · SEARCH_WORKERS(4 — 1 件終わったら 0.1 秒おいて次を送る) · ASK_CLIENTS(0) · ASK_START_S(4) ·
          CLIENT_TIMEOUT_S(60) · USER_ROLE(CS)
出力: OUT.json に要約、OUT.records.jsonl に 1 リクエスト 1 件の記録(開始時刻 · 所要時間 · 結果)。要約の「検索が返らなかった最長の時間」は、
      検索の完了と完了のあいだのいちばん長い間隔(測定の終わりまで返らなかった分も含む)。
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:18502")
DURATION = float(os.environ.get("DURATION_S", "24"))
SEARCH_WORKERS = int(os.environ.get("SEARCH_WORKERS", "4"))
ASK_CLIENTS = int(os.environ.get("ASK_CLIENTS", "0"))
ASK_START = float(os.environ.get("ASK_START_S", "4"))
TIMEOUT = float(os.environ.get("CLIENT_TIMEOUT_S", "60"))
ROLE = os.environ.get("USER_ROLE", "CS")


def call(path: str, question: str) -> tuple[str, dict]:
    req = urllib.request.Request(BASE + path, data=json.dumps({"question": question}).encode(),
                                 headers={"Content-Type": "application/json", "User-Role": ROLE, "User-Id": "9001"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return "ok", json.load(r)
    except urllib.error.HTTPError as e:
        return f"http_{e.code}", {}
    except Exception as e:  # noqa: BLE001
        return type(e).__name__, {}


def main(out: str, golden: str) -> None:
    questions = [json.loads(line)["q"] for line in open(golden, encoding="utf-8") if line.strip()]
    records, lock, t0 = [], threading.Lock(), time.monotonic()

    def worker(kind: str, n: int, start: float, pause: float) -> None:
        time.sleep(start)
        i = n
        while (begin := time.monotonic() - t0) < DURATION:
            status, body = call("/api/rag/search" if kind == "search" else "/api/rag/ask", questions[i % len(questions)])
            rec = {"kind": kind, "t": round(begin, 3), "ms": int((time.monotonic() - t0 - begin) * 1000), "status": status}
            d = body.get("degraded") or []
            if d and kind == "search":
                rec["degraded"] = d             # 埋め込み · リランクを飛ばした検索 — 速くても、いつもの検索ではない
            if kind == "ask" and status == "ok":
                rec["llm"] = "busy" if "llm_busy" in d else "degraded" if "llm" in d else "answered"
            with lock:
                records.append(rec)
            i += 1
            time.sleep(pause)

    threads = [threading.Thread(target=worker, args=("search", n, 0.0, 0.1), daemon=True) for n in range(SEARCH_WORKERS)]
    threads += [threading.Thread(target=worker, args=("ask", n, ASK_START, 0.0), daemon=True) for n in range(ASK_CLIENTS)]
    for t in threads:
        t.start()
    time.sleep(DURATION)
    deadline = time.monotonic() + 5            # 送ってしまった分は 5 秒だけ待つ。それでも返らなければ「返らなかった」と数える
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    with lock:
        done = sorted(records, key=lambda r: r["t"])
    stuck = sum(1 for t in threads if t.is_alive())

    def pct(values: list[int], p: float) -> int | None:
        return sorted(values)[min(len(values) - 1, int(len(values) * p))] if values else None

    def part(kind: str, since: float = 0.0) -> dict:
        rs = [r for r in done if r["kind"] == kind and r["t"] >= since]
        ok = [r["ms"] for r in rs if r["status"] == "ok"]
        return {"sent": len(rs), "ok": len(ok), "degraded": sum(1 for r in rs if r.get("degraded")), "p50_ms": pct(ok, 0.5), "p95_ms": pct(ok, 0.95), "max_ms": max(ok, default=None)}

    ends = sorted(r["t"] + r["ms"] / 1000 for r in done if r["kind"] == "search" and r["status"] == "ok")
    gaps = [b - a for a, b in zip([0.0, *ends], [*ends, DURATION])]
    asks = [r for r in done if r["kind"] == "ask"]
    summary = {"search": part("search"), "search_after_asks_start": part("search", ASK_START) if ASK_CLIENTS else None,
               "search_longest_silence_s": round(max(gaps), 2), "ask": part("ask") | {
                   "answered": sum(1 for r in asks if r.get("llm") == "answered"), "degraded": sum(1 for r in asks if r.get("llm") == "degraded"),
                   "answered_p50_ms": pct([r["ms"] for r in asks if r.get("llm") == "answered"], 0.5),
                   "busy": sum(1 for r in asks if r.get("llm") == "busy"),
                   "errors": sum(1 for r in asks if r["status"] != "ok")},
               "requests_still_waiting_at_end": stuck}
    json.dump({"duration_s": DURATION, "search_workers": SEARCH_WORKERS, "ask_clients": ASK_CLIENTS, "ask_start_s": ASK_START,
               "summary": summary}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(out.removesuffix(".json") + ".records.jsonl", "w", encoding="utf-8") as f:      # 大きいのでコミットしない(.gitignore)
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in done)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
