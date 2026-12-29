#!/usr/bin/env bash
# 実験 05 — LLM が遅い · 止まるとき、検索(/api/rag/search)はどこまで影響を受けるか。
#
#   experiments/05-llm-degradation/run.sh LABEL
#
#   STACK=stub(既定): テスト用の埋め込み · リランクと、LLM のスタブ(slow_llm.py)。GPU はいらない — アプリの中の影響(スレッド · 遮断器)だけを測る。
#   STACK=real      : 実際の埋め込み · リランク · LLM。GPU のあるマシンで、自分の端末から実行する — GPU の取り合いを測る。
#
# やること: 空のデータベースを作り直す → model-serving · インデックスを起動してサンプルデータを入れる →
#           条件ごとに質問サービスを起動し直し(遮断器とスレッドを新しくするため)、load.py で検索を送り続けながら回答を重ねる →
#           experiments/05-llm-degradation/runs/LABEL/<条件>.json と summary.md を書く。
# 条件(STACK=stub): search-only · ask8-fast(1 秒で答える) · ask8-hang(答えない) · ask64-instant(すぐ答える — 対照) · ask64-hang · ask64-down(接続拒否) · ask64-slow(SLOW_S 秒かけて答える)
# 条件(STACK=real): search-only · ask2 · ask4 · ask8(実際の LLM)
# 環境変数(かっこ内は既定):
#   LLM_MAX_CONCURRENT(空 = 質問サービスの既定。0 = 上限なし) LLM_KEEP_LOADED(1 — STACK=real のとき。0 = 最初の回答のときに載せる)
#   DURATION_S(24) LLM_TIMEOUT_S(8 — 質問サービスが LLM を待つ上限。本番の既定は 180 秒で、測定を短くするために縮めている) SLOW_S(6)
#   REPEAT(1 — 2 以上なら条件ごとに繰り返し、結果は <条件>-1.json, -2.json, …)
#   CONDITIONS(空 = 全部。空白区切りで一部だけ実行できる) PYTHON(python3 — domain-rag の環境) MS_PYTHON(PYTHON と同じ)
#   DB_ADMIN_URL(postgresql://postgres:postgres@127.0.0.1:5432/postgres) DB_NAME(rag_e05 — 毎回作り直す)
#   MAX_OTHER_GPU_MIB(3000 — STACK=real のとき。始める前にほかのプロセスがこれより多く GPU メモリを使っていたら止める)
#   STACK=real のとき: EMBED_MODEL(bge-m3) EMBED_DIM(1024) EMBED_DEVICE(cpu) RERANK_DTYPE(fp16) OLLAMA_URL(http://localhost:11434) LLM_MODEL(gemma4:12b)
set -euo pipefail
LABEL="${1:?LABEL を指定する(例: stub-1)}"
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../.." && pwd)"
PY="${PYTHON:-python3}"; MS_PY="${MS_PYTHON:-$PY}"
STACK="${STACK:-stub}"; DURATION_S="${DURATION_S:-24}"; LLM_TIMEOUT_S="${LLM_TIMEOUT_S:-8}"; SLOW_S="${SLOW_S:-6}"
DB_ADMIN_URL="${DB_ADMIN_URL:-postgresql://postgres:postgres@127.0.0.1:5432/postgres}"; DB_NAME="${DB_NAME:-rag_e05}"
OLLAMA_URL="${OLLAMA_URL:-http://localhost:11434}"; LLM_MODEL="${LLM_MODEL:-gemma4:12b}"
EMBED_MODEL="${EMBED_MODEL:-bge-m3}"; EMBED_DEVICE="${EMBED_DEVICE:-cpu}"; RERANK_DTYPE="${RERANK_DTYPE:-fp16}"
OUT="$HERE/runs/$LABEL"; MAX_OTHER_GPU_MIB="${MAX_OTHER_GPU_MIB:-3000}"; disturbed=""
MS_PORT=18500; INGEST_PORT=18501; QUERY_PORT=18502; LLM_PORT=18503
case "$STACK" in
  stub) EMBED_DIM=64;  ALL="search-only ask8-fast ask8-hang ask64-instant ask64-hang ask64-down ask64-slow" ;;
  real) EMBED_DIM="${EMBED_DIM:-1024}"; ALL="search-only ask2 ask4 ask8" ;;
  *) echo "⛔ STACK は stub か real" >&2; exit 1 ;;
esac
CONDITIONS="${CONDITIONS:-$ALL}"; REPEAT="${REPEAT:-1}"
names=(); for c in $CONDITIONS; do for ((i=1; i<=REPEAT; i++)); do if (( REPEAT > 1 )); then names+=("$c-$i"); else names+=("$c"); fi; done; done
mkdir -p "$OUT"
pids=(); query_pid=""; llm_pid=""; top_pid=""
cleanup() { for p in "${pids[@]:-}" $query_pid $llm_pid $top_pid; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT
wait_http() { # URL 名前 回数
  for _ in $(seq 1 "${3:-120}"); do curl -fsS -o /dev/null "$1" 2>/dev/null && return 0; sleep 0.5; done
  echo "⛔ $2 が起動しない: $1" >&2; tail -n 30 "$OUT/$2.log" >&2 || true; exit 1
}

if [[ "$STACK" == real ]]; then
  "$MS_PY" -c 'import importlib.util as u, sys; sys.exit(u.find_spec("sentence_transformers") is None)' \
    || { echo "⛔ $MS_PY に sentence-transformers がない — model-serving/requirements-gpu.txt の手順で入れる" >&2; exit 1; }
  "$PY" -I "$HERE/guard.py" busy "$OLLAMA_URL" || exit 1
  for m in "$EMBED_MODEL" "$LLM_MODEL"; do      # 前の実行で残ったモデルを下ろす(実験 02 と同じ理由)
    curl -fsS -m 30 -o /dev/null "$OLLAMA_URL/api/generate" -d "{\"model\": \"$m\", \"keep_alive\": 0}" 2>/dev/null || true
  done
  if command -v nvidia-smi >/dev/null; then
    sleep 3
    used="$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -n 1 || true)"
    if [[ "$used" =~ ^[0-9]+$ ]] && (( used > MAX_OTHER_GPU_MIB )); then
      echo "⛔ ほかのプロセスが GPU メモリを $used MiB 使っている(上限 $MAX_OTHER_GPU_MIB)— nvidia-smi で確かめて、止めてから実行する" >&2; exit 1
    fi
  fi
fi

"$PY" - "$DB_ADMIN_URL" "$DB_NAME" <<'PYEOF'
import sys, psycopg
with psycopg.connect(sys.argv[1], autocommit=True) as c:
    c.execute(f'DROP DATABASE IF EXISTS "{sys.argv[2]}"')
    c.execute(f'CREATE DATABASE "{sys.argv[2]}"')
PYEOF
export DR_DB_URL="${DB_ADMIN_URL%/*}/$DB_NAME"
cd "$ROOT/domain-rag"
"$PY" -m domain_rag.player migrate --sample >"$OUT/migrate.log"

if [[ "$STACK" == stub ]]; then
  (cd "$ROOT/model-serving" && MS_EMBED_BACKEND=hash MS_RERANK_BACKEND=lexical MS_EMBED_DIM=$EMBED_DIM \
    exec "$MS_PY" -m uvicorn app.main:app --host 127.0.0.1 --port $MS_PORT) >"$OUT/model-serving.log" 2>&1 &
else
  (cd "$ROOT/model-serving" && MS_EMBED_BACKEND=ollama MS_EMBED_MODEL="$EMBED_MODEL" MS_EMBED_DIM="$EMBED_DIM" MS_RERANK_BACKEND=cross-encoder \
    MS_EMBED_DEVICE="$EMBED_DEVICE" MS_RERANK_DTYPE="$RERANK_DTYPE" MS_OLLAMA_URL="$OLLAMA_URL" \
    exec "$MS_PY" -m uvicorn app.main:app --host 127.0.0.1 --port $MS_PORT) >"$OUT/model-serving.log" 2>&1 &
fi
pids+=($!)
wait_http "http://127.0.0.1:$MS_PORT/health" model-serving 600

export DR_EMBED_DIM="$EMBED_DIM" DR_MODEL_SERVING_URL="http://127.0.0.1:$MS_PORT" DR_PLAYER_URL="" DR_DOMAIN_ANALYSIS_DIR="$OUT/no-domain-analysis"
"$PY" -m uvicorn domain_rag.ingest_app:app --host 127.0.0.1 --port $INGEST_PORT >"$OUT/ingest.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$INGEST_PORT/health" ingest
curl -fsS -m 3600 -X POST "http://127.0.0.1:$INGEST_PORT/api/admin/ingest" >"$OUT/ingest-result.json"
"$PY" -I -c 'import json,sys; s=[x for x in json.load(open(sys.argv[1]))["sources"] if x["source"]!="domain-analysis"]; sys.exit("⛔ インデックス作成に失敗 — ingest.log を見る" if any(x["failed"] or not x["documents"] for x in s) else 0)' "$OUT/ingest-result.json"

for name in "${names[@]}"; do
  cond="$name"; (( REPEAT > 1 )) && cond="${name%-*}"
  asks=0; llm_mode=""; llm_url="http://127.0.0.1:$LLM_PORT"; timeout="$LLM_TIMEOUT_S"
  case "$STACK:$cond" in
    stub:search-only) ;;
    real:search-only) llm_url="$OLLAMA_URL"; timeout=180 ;;
    stub:ask8-fast)  asks=8;  llm_mode=1 ;;
    stub:ask8-hang)  asks=8;  llm_mode=hang ;;
    stub:ask64-instant) asks=64; llm_mode=0 ;;                 # 対照: LLM はすぐ答える — 64 本ぶんの検索の負荷だけを見る
    stub:ask64-hang) asks=64; llm_mode=hang ;;
    stub:ask64-down) asks=64 ;;                               # スタブを起動しない = 接続拒否
    stub:ask64-slow) asks=64; llm_mode="$SLOW_S" ;;
    real:ask2) asks=2; llm_url="$OLLAMA_URL"; timeout=180 ;;
    real:ask4) asks=4; llm_url="$OLLAMA_URL"; timeout=180 ;;
    real:ask8) asks=8; llm_url="$OLLAMA_URL"; timeout=180 ;;
    *) echo "⛔ 知らない条件: $cond(STACK=$STACK)" >&2; exit 1 ;;
  esac
  if [[ -n "$llm_mode" ]]; then
    "$PY" -I "$HERE/slow_llm.py" $LLM_PORT "$llm_mode" & llm_pid=$!
    sleep 0.5
  fi
  ${LLM_MAX_CONCURRENT:+env DR_LLM_MAX_CONCURRENT="$LLM_MAX_CONCURRENT"} \
  env DR_LLM_KEEP_LOADED="$([[ "$STACK" == real ]] && echo "${LLM_KEEP_LOADED:-1}" || echo 0)" DR_OLLAMA_URL="$llm_url" DR_LLM_MODEL="$LLM_MODEL" DR_LLM_TIMEOUT_S="$timeout" \
    "$PY" -m uvicorn domain_rag.query_app:app --host 127.0.0.1 --port $QUERY_PORT >"$OUT/query-$name.log" 2>&1 & query_pid=$!
  wait_http "http://127.0.0.1:$QUERY_PORT/health" "query-$name"
  if [[ "$STACK" == real ]]; then      # 起動時に LLM を載せる設定なら、載せ終わるまで待つ(実際の運用でも、起動のときに済んでいる)
    for _ in $(seq 1 240); do curl -fsS "http://127.0.0.1:$QUERY_PORT/health" | grep -q '"loading"' || break; sleep 0.5; done
    echo "LLM: $(curl -fsS "http://127.0.0.1:$QUERY_PORT/health")"
  fi
  [[ "$STACK" == real ]] && curl -fsS -m 300 -o /dev/null -X POST "http://127.0.0.1:$QUERY_PORT/api/rag/search" \
    -H 'Content-Type: application/json' -H 'User-Role: CS' -d '{"question":"ウォームアップ"}' || true     # モデルの読み込みを測定に入れない
  echo "== $name(回答のクライアント $asks)"
  # 遅い区間が出たときに、そのとき CPU を使っていたプロセスを見るため(*.log なのでコミットされない)。
  if [[ "$STACK" == real ]] && command -v top >/dev/null; then
    (exec top -b -d 1 -o %CPU -w 160) 2>/dev/null > >(awk '/^top -/{n=0; print} /^ *[0-9]+ /{if (n++ < 8) print}' >"$OUT/top-$name.log") & top_pid=$!
  fi
  BASE="http://127.0.0.1:$QUERY_PORT" DURATION_S="$DURATION_S" ASK_CLIENTS="$asks" \
    "$PY" -I "$HERE/load.py" "$OUT/$name.json" "$ROOT/ops/rag-eval/golden-gns-ja.jsonl"
  if [[ -n "$top_pid" ]]; then kill "$top_pid" 2>/dev/null || true; wait "$top_pid" 2>/dev/null || true; top_pid=""; fi
  # 載せたままにしたはずの LLM が、ほかの作業のリクエストで載せ直されていないか。載せ直されていれば、この条件の数値は使えない。
  if [[ "$STACK" == real && "${LLM_KEEP_LOADED:-1}" == 1 ]] && ! "$PY" -I "$HERE/guard.py" held "$OLLAMA_URL" "$LLM_MODEL"; then
    echo "⚠️ $name: LLM が載せ直された — ほかの作業と重なった可能性が高い。この条件の数値は使わない" >&2; disturbed="$disturbed $name"
  fi
  kill "$query_pid" 2>/dev/null || true; wait "$query_pid" 2>/dev/null || true; query_pid=""
  if [[ -n "$llm_pid" ]]; then kill "$llm_pid" 2>/dev/null || true; wait "$llm_pid" 2>/dev/null || true; llm_pid=""; fi
done

"$PY" -I - "$OUT" "$STACK" "$LABEL" "$LLM_TIMEOUT_S" "$SLOW_S" "$(git -C "$ROOT" rev-parse --short HEAD)" "$LLM_MODEL" "${names[@]}" <<'PYEOF' | tee "$OUT/summary.md"
import datetime, json, os, sys
settings = " · ".join(f"{k}={os.environ[k]}" for k in ("DR_LLM_NUM_GPU", "DR_LLM_NUM_THREAD", "MS_EMBED_NUM_THREAD") if os.environ.get(k)) or "設定の指定なし"
out, stack, label, timeout, slow, commit, llm, *conds = sys.argv[1:]
print(f"<!-- {label} · STACK={stack} · {datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')} · コミット {commit}"
      + (f" · LLM の待ち時間の上限 {timeout} 秒 · ask64-slow は {slow} 秒" if stack == "stub" else f" · {llm} · {settings}") + " -->")
print("| 条件 | 検索 成功/送信(うち縮退) | 検索 p50 ms | p95 ms | 最大 ms | 検索が返らなかった最長の時間(秒) | 回答 答えた/縮退/上限で断った/エラー | 答えた回答の p50 ms | 終了時に待っていたリクエスト |")
print("|---|---|---|---|---|---|---|---|---|")
for c in conds:
    d = json.load(open(f"{out}/{c}.json"))
    s, se, a = d["summary"], (d["summary"]["search_after_asks_start"] or d["summary"]["search"]), d["summary"]["ask"]
    print(f"| {c} | {se['ok']}/{se['sent']}({se.get('degraded', 0)}) | {se['p50_ms']} | {se['p95_ms']} | {se['max_ms']} | {s['search_longest_silence_s']} | "
          f"{a['answered']}/{a['degraded']}/{a.get('busy', 0)}/{a['errors']} | {a['answered_p50_ms'] if a['answered'] else '—'} | {s['requests_still_waiting_at_end']} |")
PYEOF
[[ -z "$disturbed" ]] || echo "⚠️ ほかの作業と重なった条件(使わない):$disturbed" | tee -a "$OUT/summary.md"
echo "→ $OUT"
