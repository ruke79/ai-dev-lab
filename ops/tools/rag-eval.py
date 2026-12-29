#!/usr/bin/env python3
"""RAG ゴールデンセット評価 — 検索(Recall@k · MRR · nDCG@k)と回答(拒否 · 引用)を同じ質問で測る。

正解はチャンクではなく**ドキュメント**(source:path)である — チャンクの境界はチャンカーを変えるたびに動くが、「この質問の答えはこのドキュメントにある」ことは
変わらない。検索結果のチャンクをドキュメントに畳み(最初の順位だけを残す)、ドキュメントの順位で測る。
  relevant = 答えのあるドキュメント(グレード 2) · also = 一緒に出ても正しいドキュメント(グレード 1) · relevant が [] なら「答えのない質問」(kind=unanswerable)

ドキュメントの順位だけでは「正解のドキュメントの、答えが書かれていない別のチャンク」が出ても正解に見える(2026-12-28: リランクの
最大長を縮めたときに、これで 2 問の取りこぼしを見逃した)。質問に answer_in(答えの文に出てくる語句のリスト)があれば、
**そのどれかを含むチャンク**の順位も測る — ctx_hit@N は、LLM に渡す上位 N 件(CTX_K、サービスの top_k と同じ 6)に答えのチャンクが入った割合。

  must = 回答に入っているべき語(正規表現のリスト。すべて一致で正答)。粗い判定なので、一致しなかった回答は report が全文を出す — 人が読んで確かめる。

  validate  [GOLDEN]                 質問ファイルの検査(形式 · 重複 id) — ネットワーク不要
  run       [GOLDEN]                 BASE の /api/rag/search を質問ごとに 1 回 → OUT(jsonl、質問ごとに 1 行)
                                     ASK=1 なら /api/rag/ask も(LLM — 質問ごとに数秒〜数十秒)
  report    RUN.jsonl                指標 — 全体 · kind ごと
  compare   A.jsonl B.jsonl          2 つの実行を同じ質問どうしで — 指標の差と順位が変わった質問
  baseline  RUN.jsonl BASELINE.json  実行結果から基準値ファイルを作る(検索を意図して変えたときに更新する)
  gate      RUN.jsonl BASELINE.json  基準値と比べる — 指標が許容幅(TOLERANCE、既定 0.01)を超えて下がる、縮退がある、
                                     呼び出しに失敗した質問がある、のいずれかで終了コード 1(CI のゲート)
  selftest                           指標の計算を固定の例で確認

環境変数: BASE(http://localhost:8102) · OUT(build/rag-eval/run-<UTC>.jsonl) · K(10) · CTX_K(6) · ASK(0) · TIMEOUT_S(60、ASK なら 300) · GAP_MS(0)
外部パッケージ不要 — `python3 -I ops/tools/rag-eval.py run` で実行する。
"""
import datetime
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request

ENV = os.environ
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DEFAULT_GOLDEN = os.path.join(ROOT, "ops", "rag-eval", "golden-domain-analysis-ja.jsonl")
KINDS = {"howto", "fact", "concept", "incident", "decision", "unanswerable",
         "paragraph", "table", "image"}      # 後ろの 3 つは公開データ(ops/tools/allganize-ja.py) — 答えがページのどこにあるか
# 質問応答サービスの固定文言(domain_rag/answer.py) — 拒否として数える。
def _headers():
    """USER_ROLE があれば、ゲートウェイが付けるロールヘッダーを模倣する — 閲覧権限のかかったソースを評価するとき。"""
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    if os.environ.get("USER_ROLE"):
        h["User-Role"] = os.environ["USER_ROLE"]
    return h


REFUSALS = ("資料から回答が見つかりませんでした。", "関連するドキュメントが見つかりませんでした。")


def die(msg):
    print(f"⛔ {msg}", file=sys.stderr)
    sys.exit(1)


# ------------------------------------------------------------------ 質問ファイル
def load_jsonl(path):
    if not os.path.isfile(path):
        die(f"ファイルがない: {path}")
    rows = []
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError as e:
                die(f"{path}:{i} JSON ではない — {e}")
    return rows


def validate(rows):
    errors, seen = [], set()
    for r in rows:
        rid = r.get("id")
        if not rid or rid in seen:
            errors.append(f"id がないか重複している: {rid!r}")
        seen.add(rid)
        if not isinstance(r.get("q"), str) or not r["q"].strip():
            errors.append(f"{rid}: q が空である")
        if r.get("kind") not in KINDS:
            errors.append(f"{rid}: kind は {sorted(KINDS)} のいずれか")
        rel = r.get("relevant")
        if not isinstance(rel, list):
            errors.append(f"{rid}: relevant はリスト")
            continue
        for key in rel + r.get("also", []):
            if ":" not in key:
                errors.append(f"{rid}: '{key}' は source:path の形式でなければならない")
        for m in r.get("must", []):
            try:
                re.compile(m)
            except re.error as e:
                errors.append(f"{rid}: must の正規表現が誤っている {m!r} ({e})")
        if (r.get("kind") == "unanswerable") != (len(rel) == 0):
            errors.append(f"{rid}: relevant が [] であることと kind=unanswerable はセット")
        ain = r.get("answer_in")
        if ain is not None:
            if not isinstance(ain, list) or not ain or not all(isinstance(x, str) and squash(x) for x in ain):
                errors.append(f"{rid}: answer_in は空でない文字列のリスト")
            elif not rel:
                errors.append(f"{rid}: 答えのない質問に answer_in は付けない")
    return errors


# ------------------------------------------------------------------ 指標
def grades(row):
    g = {k: 1 for k in row.get("also", [])}
    g.update({k: 2 for k in row["relevant"]})
    return g


def fold_documents(hits):
    """チャンクの順位 → ドキュメントの順位(最初の順位のみ)。"""
    out, seen = [], set()
    for h in hits:
        key = f"{h['source']}:{h['path']}"
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def metrics(docs, row, k):
    """1 つの質問の検索指標。答えのない質問は None(検索指標から除く)。"""
    rel = set(row["relevant"])
    if not rel:
        return None
    g = grades(row)
    top = docs[:k]
    first = next((i for i, d in enumerate(docs) if d in rel), None)
    dcg = sum((2 ** g.get(d, 0) - 1) / math.log2(i + 2) for i, d in enumerate(top))
    ideal = sorted(g.values(), reverse=True)[:k]
    idcg = sum((2 ** v - 1) / math.log2(i + 2) for i, v in enumerate(ideal))
    return {
        "hit": 1.0 if first is not None and first < k else 0.0,
        "recall": len(rel & set(top)) / len(rel),
        "mrr": 0.0 if first is None or first >= k else 1.0 / (first + 1),
        "ndcg": dcg / idcg if idcg else 0.0,
        "rank": None if first is None else first + 1,
    }


def squash(text):
    """空白を除いた文字列 — チャンクの改行 · 表の桁揃えで語句が切れても一致させる。"""
    return "".join(text.split())


def chunk_rank(hits, answer_in):
    """answer_in のどれかを含む最初のチャンクの順位(1 始まり)。なければ None。"""
    keys = [squash(x) for x in answer_in]
    for i, h in enumerate(hits):
        body = squash(h.get("content") or "")
        if any(k in body for k in keys):
            return i + 1
    return None


def must_ok(r):
    return not r.get("refused") and all(re.search(m, r.get("answer") or "") for m in r.get("must", []))


def percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))]


def summarize(results, k):
    m = [r["metrics"] for r in results if r.get("metrics")]
    out = {"n": len(results), "scored": len(m)}
    for name in ("hit", "recall", "mrr", "ndcg"):
        out[f"{name}@{k}"] = round(statistics.fmean(x[name] for x in m), 4) if m else None
    for top in (1, 3):
        out[f"top{top}"] = round(sum(x["rank"] is not None and x["rank"] <= top for x in m) / len(m), 4) if m else None
    lat = [r["search_ms"] for r in results if r.get("search_ms") is not None]
    out["search_p50_ms"], out["search_p95_ms"] = percentile(lat, 50), percentile(lat, 95)
    degraded = sum(1 for r in results if r.get("degraded"))
    out["degraded"] = degraded
    ctx = [r for r in results if "chunk_rank" in r]
    if ctx:
        n = int(ctx[0].get("ctx_k", 6))
        ranks = [r["chunk_rank"] for r in ctx]
        out["ctx_scored"] = len(ctx)
        out[f"ctx_hit@{n}"] = round(sum(1 for x in ranks if x is not None and x <= n) / len(ctx), 4)
        out[f"chunk_mrr@{k}"] = round(statistics.fmean(1 / x if x is not None and x <= k else 0.0 for x in ranks), 4)
    asked = [r for r in results if "answer" in r]
    if asked:
        ans = [r for r in asked if r["relevant"]]
        una = [r for r in asked if not r["relevant"]]
        out["answer_refusal_rate"] = round(sum(r["refused"] for r in ans) / len(ans), 4) if ans else None
        if ctx:
            # 拒否の内訳 — 答えのチャンクが LLM に渡っていたか(渡っていれば生成側、いなければ検索側の問題)。
            n = int(ctx[0].get("ctx_k", 6))
            ref = [r for r in ans if r["refused"] and "chunk_rank" in r]
            out["refused_ctx_hit"] = sum(1 for r in ref if r["chunk_rank"] is not None and r["chunk_rank"] <= n)
            out["refused_ctx_miss"] = len(ref) - out["refused_ctx_hit"]
        out["unanswerable_refused"] = round(sum(r["refused"] for r in una) / len(una), 4) if una else None
        cited = [c for r in ans for c in r.get("cited", [])]
        ok = [c for r in ans for c in r.get("cited", []) if c in r["relevant"] or c in r.get("also", [])]
        judged = [r for r in ans if r.get("must")]
        out["answer_must_ok"] = f"{sum(must_ok(r) for r in judged)}/{len(judged)}" if judged else None
        out["citation_precision"] = round(len(ok) / len(cited), 4) if cited else None
        alat = [r["ask_ms"] for r in asked if r.get("ask_ms") is not None]
        out["ask_p50_ms"], out["ask_p95_ms"] = percentile(alat, 50), percentile(alat, 95)
        llm = [r["ask_timings"]["llmMs"] for r in asked if "llmMs" in r.get("ask_timings", {})]
        out["llm_p50_ms"], out["llm_p95_ms"] = percentile(llm, 50), percentile(llm, 95)
        out["ask_degraded"] = sum(1 for r in asked if r.get("ask_degraded"))
    return out


# ------------------------------------------------------------------ 実行
def post(base, path, body, timeout):
    req = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers=_headers())
    t = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as res:
        data = json.loads(res.read().decode("utf-8"))
    return data, int((time.monotonic() - t) * 1000)


def run(golden_path):
    rows = load_jsonl(golden_path)
    errs = validate(rows)
    if errs:
        die("質問ファイルのエラー:\n  " + "\n  ".join(errs))
    base = ENV.get("BASE", "http://localhost:8102")
    k = int(ENV.get("K", "10"))
    ctx_k = int(ENV.get("CTX_K", "6"))
    ask = ENV.get("ASK", "0") == "1"
    timeout = float(ENV.get("TIMEOUT_S", "300" if ask else "60"))
    gap = int(ENV.get("GAP_MS", "0")) / 1000
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ENV.get("OUT", os.path.join(ROOT, "build", "rag-eval", f"run-{stamp}.jsonl"))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    results = []
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"_meta": {"base": base, "k": k, "ask": ask, "golden": os.path.basename(golden_path),
                                       "at": stamp}}, ensure_ascii=False) + "\n")
        for row in rows:
            r = {"id": row["id"], "kind": row["kind"], "q": row["q"], "relevant": row["relevant"], "also": row.get("also", []),
                 "must": row.get("must", [])}
            try:
                want = row.get("answer_in")
                body = {"question": row["q"], "topK": max(k, ctx_k)}
                if want:
                    body["includeContent"] = True
                data, ms = post(base, "/api/rag/search", body, timeout)
                hits = data.get("hits", [])
                docs = fold_documents(hits)
                r.update(search_ms=ms, docs=docs, terms=data.get("terms"), degraded=data.get("degraded", []),
                         reranked=data.get("reranked"), metrics=metrics(docs, row, k))
                if want:
                    if hits and "content" not in hits[0]:
                        raise ValueError("サービスが includeContent に対応していない — チャンクの順位を測れない")
                    r.update(chunk_rank=chunk_rank(hits, want), ctx_k=ctx_k)
                if ask:
                    a, ams = post(base, "/api/rag/ask", {"question": row["q"]}, timeout)
                    answer = a.get("answer") or ""
                    r.update(ask_ms=ams, answer=answer, model=a.get("model"),
                             refused=bool(a.get("refused")) or any(x in answer for x in REFUSALS),
                             cited=[f"{s['source']}:{s['path']}" for s in a.get("sources", []) if s.get("cited")],
                             ask_degraded=a.get("degraded", []), ask_timings=a.get("timings", {}))
            except (urllib.error.URLError, OSError, ValueError) as e:
                r["error"] = str(e)
            results.append(r)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            mark = "✗" if r.get("error") else ("·" if not r.get("metrics") else ("✓" if r["metrics"]["hit"] else "✗"))
            print(f"{mark} {row['id']:<8} {r.get('search_ms', '-'):>5}ms  {row['q']}", flush=True)
            if gap:
                time.sleep(gap)
    print(f"\n→ {out}")
    print_report(results, k)
    failed = sum(1 for r in results if r.get("error"))
    if failed:
        die(f"{failed} 件の質問で呼び出しに失敗した(サービスは起動しているか? BASE={base})")


def read_run(path):
    rows = load_jsonl(path)
    meta = rows[0].get("_meta", {}) if rows and "_meta" in rows[0] else {}
    return meta, [r for r in rows if "_meta" not in r]


def print_report(results, k):
    s = summarize(results, k)
    print(json.dumps(s, ensure_ascii=False, indent=2))
    by_kind = {}
    for r in results:
        by_kind.setdefault(r["kind"], []).append(r)
    print(f"\n{'kind':<14}{'n':>4}{'hit@' + str(k):>9}{'mrr':>8}{'ndcg':>8}")
    for kind, rs in sorted(by_kind.items()):
        ks = summarize(rs, k)
        fmt = lambda v: "-" if v is None else f"{v:.3f}"
        print(f"{kind:<14}{len(rs):>4}{fmt(ks[f'hit@{k}']):>9}{fmt(ks[f'mrr@{k}']):>8}{fmt(ks[f'ndcg@{k}']):>8}")
    ctx = [r for r in results if "chunk_rank" in r]
    if ctx:
        n = int(ctx[0].get("ctx_k", 6))
        hidden = [r for r in ctx if (r["chunk_rank"] is None or r["chunk_rank"] > n) and r.get("metrics") and r["metrics"]["hit"]]
        if hidden:
            print(f"\nドキュメントは出たが、答えのチャンクが上位 {n} 件にない質問:")
            for r in hidden:
                print(f"  {r['id']}: {r['q']}\n    ドキュメントの順位 {r['metrics']['rank']} · 答えのチャンクの順位 {r['chunk_rank']}")
    misses = [r for r in results if r.get("metrics") and not r["metrics"]["hit"]]
    if misses:
        print("\n取りこぼした質問(上位 3 ドキュメント):")
        for r in misses:
            print(f"  {r['id']}: {r['q']}\n    正解 {r['relevant']}\n    結果 {r.get('docs', [])[:3]}")
    asked = [r for r in results if "answer" in r]
    wrong = [r for r in asked if (r["relevant"] and (r["refused"] or not must_ok(r))) or (not r["relevant"] and not r["refused"])]
    if wrong:
        print("\n人が確かめる回答(must に合わない · 拒否した · 答えのない質問に答えた):")
        for r in wrong:
            print(f"  {r['id']}: {r['q']}\n    must {r.get('must', [])}\n    回答 {' '.join(r['answer'].split())}")


def report(path):
    meta, results = read_run(path)
    print_report(results, int(meta.get("k", ENV.get("K", "10"))))


def compare(a_path, b_path):
    ma, a = read_run(a_path)
    mb, b = read_run(b_path)
    k = int(ma.get("k", 10))
    if int(mb.get("k", 10)) != k:
        die("2 つの実行の K が異なる")
    sa, sb = summarize(a, k), summarize(b, k)
    print(f"{'指標':<24}{'A':>10}{'B':>10}{'B-A':>10}")
    for key in sa:
        va, vb = sa.get(key), sb.get(key)
        diff = "" if not isinstance(va, (int, float)) or not isinstance(vb, (int, float)) else f"{vb - va:+.4f}"
        print(f"{key:<24}{str(va):>10}{str(vb):>10}{diff:>10}")
    bi = {r["id"]: r for r in b}
    moved = []
    for r in a:
        o = bi.get(r["id"])
        if not o or not r.get("metrics") or not o.get("metrics"):
            continue
        ra, rb = r["metrics"]["rank"], o["metrics"]["rank"]
        if ra != rb:
            moved.append((r["id"], ra, rb, r["q"]))
    if moved:
        print("\n最初の正解の順位が変わった質問(A → B、None = 見つからず):")
        for rid, ra, rb, q in moved:
            print(f"  {rid:<8} {ra} → {rb}  {q}")


# ------------------------------------------------------------------ 基準値とゲート
GATE_METRICS = ("hit", "recall", "mrr", "ndcg")


def make_baseline(meta, results):
    k = int(meta.get("k", 10))
    s = summarize(results, k)
    return {"golden": meta.get("golden"), "k": k, "questions": len(results),
            "metrics": {f"{m}@{k}": s[f"{m}@{k}"] for m in GATE_METRICS},
            "ranks": {r["id"]: r["metrics"]["rank"] for r in results if r.get("metrics")}}


def gate_check(base, meta, results, tolerance):
    """基準値との比較。戻り値は (失敗の理由のリスト, 知らせるだけの行のリスト)。"""
    k = int(meta.get("k", 10))
    fails, notes = [], []
    if k != base["k"] or meta.get("golden") != base.get("golden"):
        return [f"基準値と条件が違う: 基準値 {base.get('golden')} K={base['k']} · 実行 {meta.get('golden')} K={k}"], notes
    errors = [r["id"] for r in results if r.get("error")]
    if errors:
        fails.append(f"呼び出しに失敗した質問: {errors}")
    degraded = [r["id"] for r in results if r.get("degraded")]
    if degraded:
        fails.append(f"縮退して答えた質問(上流が落ちている): {degraded}")
    if len(results) != base["questions"]:
        fails.append(f"質問数が違う: 基準値 {base['questions']} · 実行 {len(results)}(質問を変えたら基準値を作り直す)")
    s = summarize(results, k)
    for name, want in base["metrics"].items():
        got = s.get(name)
        if got is None or got < want - tolerance:
            fails.append(f"{name}: {got} < 基準値 {want}(許容幅 {tolerance})")
        elif got > want + tolerance:
            notes.append(f"{name}: {got} > 基準値 {want} — 良くなった。基準値を更新する")
    inf = float("inf")
    for r in results:
        if not r.get("metrics") or r["id"] not in base["ranks"]:
            continue
        was, now = base["ranks"][r["id"]], r["metrics"]["rank"]
        if was != now:
            worse = (now or inf) > (was or inf)
            notes.append(f"{r['id']}: 最初の正解の順位 {was} → {now}{'(悪化)' if worse else ''}  {r['q']}")
    return fails, notes


def baseline(run_path, out_path):
    meta, results = read_run(run_path)
    if any(r.get("error") for r in results):
        die("呼び出しに失敗した質問がある実行からは基準値を作らない")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(make_baseline(meta, results), fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"基準値を書いた → {out_path}")


def gate(run_path, baseline_path):
    meta, results = read_run(run_path)
    if not os.path.isfile(baseline_path):
        die(f"基準値ファイルがない: {baseline_path}(baseline コマンドで作る)")
    with open(baseline_path, encoding="utf-8") as fh:
        base = json.load(fh)
    fails, notes = gate_check(base, meta, results, float(ENV.get("TOLERANCE", "0.01")))
    for n in notes:
        print(f"· {n}")
    if fails:
        die("ゲート失敗:\n  " + "\n  ".join(fails))
    print("gate ok")


# ------------------------------------------------------------------ セルフテスト
def selftest():
    row = {"id": "t", "kind": "fact", "q": "q", "relevant": ["s:a"], "also": ["s:b"]}
    docs = fold_documents([{"source": "s", "path": p} for p in ["c", "b", "b", "a"]])
    assert docs == ["s:c", "s:b", "s:a"], docs
    m = metrics(docs, row, 10)
    assert m["hit"] == 1.0 and m["rank"] == 3 and abs(m["mrr"] - 1 / 3) < 1e-9, m
    # DCG = (2^1-1)/log2(3) + (2^2-1)/log2(4) · IDCG = 3/log2(2) + 1/log2(3)
    expect = (1 / math.log2(3) + 3 / 2) / (3 + 1 / math.log2(3))
    assert abs(m["ndcg"] - expect) < 1e-9, (m["ndcg"], expect)
    assert metrics(docs, row, 2)["hit"] == 0.0 and metrics(docs, row, 2)["mrr"] == 0.0
    assert metrics(["s:a"], row, 10)["ndcg"] < 1.0  # also が欠けると理想(ideal)より低い
    assert metrics([], {"id": "u", "kind": "unanswerable", "q": "q", "relevant": []}, 10) is None
    assert percentile([5, 1, 3, 2, 4], 50) == 3 and percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95) == 10
    assert validate([row, row]) == ["id がないか重複している: 't'"]
    assert validate([{"id": "x", "kind": "fact", "q": "q", "relevant": []}])
    s = summarize([{"kind": "fact", "relevant": ["s:a"], "metrics": m, "search_ms": 10, "answer": "A [1]",
                    "refused": False, "cited": ["s:a", "s:z"]},
                   {"kind": "unanswerable", "relevant": [], "metrics": None, "search_ms": 20, "answer": REFUSALS[0],
                    "refused": True, "cited": []}], 10)
    assert s["hit@10"] == 1.0 and s["citation_precision"] == 0.5 and s["unanswerable_refused"] == 1.0, s
    assert s["answer_refusal_rate"] == 0.0 and s["search_p95_ms"] == 20, s
    # チャンクの順位 — 空白 · 改行をまたいで一致する。ドキュメントは出ても答えのチャンクが下なら ctx_hit は 0。
    hits = [{"content": "図だけ"}, {"content": "発行時点の\n revision を固定"}]
    assert chunk_rank(hits, ["発行時点のrevision"]) == 2 and chunk_rank(hits, ["ない語句"]) is None
    assert chunk_rank(hits, ["ない語句", "図だけ"]) == 1
    c = summarize([{"kind": "fact", "relevant": ["s:a"], "metrics": m, "chunk_rank": 2, "ctx_k": 1, "answer": REFUSALS[0], "refused": True},
                   {"kind": "fact", "relevant": ["s:a"], "metrics": m, "chunk_rank": 1, "ctx_k": 1, "answer": "A", "refused": False},
                   {"kind": "fact", "relevant": ["s:a"], "metrics": m, "chunk_rank": None, "ctx_k": 1, "answer": "A", "refused": False}], 10)
    assert c["ctx_scored"] == 3 and c["ctx_hit@1"] == round(1 / 3, 4) and c["chunk_mrr@10"] == 0.5, c
    assert c["refused_ctx_miss"] == 1 and c["refused_ctx_hit"] == 0, c
    assert "ctx_scored" not in s
    assert validate([dict(row, answer_in=[])]) and validate([dict(row, answer_in=[" "])]) and not validate([dict(row, answer_in=["x"])])
    assert validate([{"id": "u", "kind": "unanswerable", "q": "q", "relevant": [], "answer_in": ["x"]}])
    assert s["top1"] == 0.0 and s["top3"] == 1.0, s
    ok = {"relevant": ["s:a"], "must": ["12人|十二人", "無料"], "refused": False, "answer": "最大12人で、無料です [1]"}
    assert must_ok(ok) and not must_ok({**ok, "answer": "最大12人です"}) and not must_ok({**ok, "refused": True})
    assert validate([{**row, "must": ["("]}])
    meta = {"k": 10, "golden": "g.jsonl"}
    good = [{"id": "a", "q": "q", "kind": "fact", "relevant": ["s:a"], "metrics": metrics(["s:a"], row, 10)},
            {"id": "b", "q": "q", "kind": "fact", "relevant": ["s:a"], "metrics": metrics(["s:c", "s:a"], row, 10)}]
    base = make_baseline(meta, good)
    assert base["ranks"] == {"a": 1, "b": 2} and base["metrics"]["mrr@10"] == 0.75, base
    assert gate_check(base, meta, good, 0.01) == ([], [])
    bad = [good[0], dict(good[1], metrics=metrics(["s:c"], row, 10))]
    fails, notes = gate_check(base, meta, bad, 0.01)
    assert len(fails) == 4 and any("b:" in n and "悪化" in n for n in notes), (fails, notes)
    assert gate_check(base, meta, [good[0], dict(good[1], degraded=["embedding"])], 0.01)[0]
    assert gate_check(base, meta, [good[0], dict(good[1], error="x")], 0.01)[0]
    assert gate_check(base, {"k": 5, "golden": "g.jsonl"}, good, 0.01)[0]
    better = [good[0], dict(good[1], metrics=metrics(["s:a"], row, 10))]
    fails, notes = gate_check(base, meta, better, 0.01)
    assert not fails and any("良くなった" in n for n in notes), (fails, notes)
    print("selftest ok")


def main(argv):
    if len(argv) < 2:
        die(__doc__)
    cmd, args = argv[1], argv[2:]
    if cmd == "validate":
        errs = validate(load_jsonl(args[0] if args else DEFAULT_GOLDEN))
        if errs:
            die("\n".join(errs))
        print("ok")
    elif cmd == "run":
        run(args[0] if args else DEFAULT_GOLDEN)
    elif cmd == "report" and len(args) == 1:
        report(args[0])
    elif cmd == "compare" and len(args) == 2:
        compare(args[0], args[1])
    elif cmd == "baseline" and len(args) == 2:
        baseline(args[0], args[1])
    elif cmd == "gate" and len(args) == 2:
        gate(args[0], args[1])
    elif cmd == "selftest":
        selftest()
    else:
        die(__doc__)


if __name__ == "__main__":
    main(sys.argv)
