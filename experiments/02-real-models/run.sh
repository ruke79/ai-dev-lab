#!/usr/bin/env bash
# 実験 02 — 実際の埋め込み · リランク · LLM で、検索と回答を測る。GPU のあるマシンで、自分の端末から実行する。
#
#   experiments/02-real-models/run.sh LABEL
#
# 例(条件を変えて 3 回):
#   RERANK_BACKEND=none          experiments/02-real-models/run.sh embed-only        # 埋め込みだけ
#   RERANK_BACKEND=cross-encoder experiments/02-real-models/run.sh embed-rerank      # + リランク
#   RERANK_BACKEND=cross-encoder ASK=1 experiments/02-real-models/run.sh full        # + LLM の回答
#
# やること: 空のデータベースを作り直す → model-serving · インデックス · 質問サービスを起動 → サンプルデータと設計ドキュメントをインデックス →
#           ゴールデンセット 2 つ(gns 9 問 · domain-analysis 13 問)を評価 → experiments/02-real-models/runs/LABEL/ に結果と設定を書く。
# 前提: PostgreSQL + pgvector(リポジトリのルートで docker compose up -d) · Ollama に埋め込みモデル(と ASK=1 なら LLM)が入っている ·
#       PYTHON に domain-rag/requirements.txt、MS_PYTHON に model-serving/requirements.txt(cross-encoder なら requirements-gpu.txt)が入っている。
# 環境変数(かっこ内は既定):
#   EMBED_BACKEND(ollama) EMBED_MODEL(bge-m3) EMBED_DIM(1024) RERANK_BACKEND(cross-encoder) RERANK_DEVICE(auto)
#   EMBED_DEVICE(auto — cpu なら埋め込みを GPU に載せない) RERANK_DTYPE(auto — fp16 なら半精度、GPU 専用)
#   OLLAMA_URL(http://localhost:11434) LLM_MODEL(gemma4:12b) ASK(0) K(10)
#   DB_ADMIN_URL(postgresql://postgres:postgres@127.0.0.1:5432/postgres) DB_NAME(rag_e02 — 毎回作り直す)
#   DOMAIN_ANALYSIS_DIR(リポジトリの隣の domain-analysis。なければ設計ドキュメントの評価は飛ばす) PYTHON(python3 — domain-rag の環境)
#   MS_PYTHON(PYTHON と同じ — model-serving の仮想環境を分けているときに指定する)
set -euo pipefail
LABEL="${1:?LABEL を指定する(例: embed-rerank)}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-python3}"; MS_PY="${MS_PYTHON:-$PY}"
EMBED_BACKEND="${EMBED_BACKEND:-ollama}"; EMBED_MODEL="${EMBED_MODEL:-bge-m3}"; EMBED_DIM="${EMBED_DIM:-1024}"
RERANK_BACKEND="${RERANK_BACKEND:-cross-encoder}"; RERANK_DEVICE="${RERANK_DEVICE:-auto}"
EMBED_DEVICE="${EMBED_DEVICE:-auto}"; RERANK_DTYPE="${RERANK_DTYPE:-auto}"
OLLAMA_URL="${OLLAMA_URL:-http://localhost:11434}"; LLM_MODEL="${LLM_MODEL:-gemma4:12b}"; ASK="${ASK:-0}"
DB_ADMIN_URL="${DB_ADMIN_URL:-postgresql://postgres:postgres@127.0.0.1:5432/postgres}"; DB_NAME="${DB_NAME:-rag_e02}"
DA_DIR="${DOMAIN_ANALYSIS_DIR:-$ROOT/../domain-analysis}"
OUT="$ROOT/experiments/02-real-models/runs/$LABEL"
MS_PORT=18200; INGEST_PORT=18201; QUERY_PORT=18202
mkdir -p "$OUT"
pids=()
cleanup() { for p in "${pids[@]:-}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT
wait_http() { # URL 名前 回数
  for _ in $(seq 1 "${3:-120}"); do
    curl -fsS -o /dev/null "$1" 2>/dev/null && return 0
    kill -0 "${pids[-1]}" 2>/dev/null || break          # 起動に失敗して終了していたら、待たずに止める
    sleep 1
  done
  echo "⛔ $2 が起動しない: $1" >&2; tail -n 30 "$OUT/$2.log" >&2 || true; exit 1
}

if [[ "$RERANK_BACKEND" == cross-encoder ]] && ! "$MS_PY" -c 'import importlib.util as u, sys; sys.exit(u.find_spec("sentence_transformers") is None)'; then
  echo "⛔ $MS_PY に sentence-transformers がない(リランクに必要) — model-serving/requirements-gpu.txt の手順で入れる" >&2; exit 1
fi

# 前の実行で Ollama に残ったモデルを下ろす — 残っていると、GPU に載る層の数が前の条件のまま引き継がれ、この条件の測定にならない。
if [[ "$EMBED_BACKEND" == ollama || "$ASK" == 1 ]]; then
  for m in "$EMBED_MODEL" "$LLM_MODEL"; do
    curl -fsS -m 30 -o /dev/null "$OLLAMA_URL/api/generate" -d "{\"model\": \"$m\", \"keep_alive\": 0}" 2>/dev/null \
      || echo "(Ollama から $m を下ろせなかった — 読み込まれていなければ問題ない)"
  done
fi

# この実験のモデルを載せる前に、ほかのプロセスが使っている GPU メモリ(MiB)。プロセス名は書かない — 個人の環境の情報なので。
gpu_before=""
if command -v nvidia-smi >/dev/null; then
  sleep 3                                              # 下ろしたモデルのメモリが戻るのを待つ
  gpu_before="$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -n 1 || true)"
  echo "開始前の GPU メモリ使用量: ${gpu_before:-不明} MiB"
fi

# 毎回、空のデータベースから始める — 別の次元や別のモデルで作ったインデックスを混ぜないため。
"$PY" - "$DB_ADMIN_URL" "$DB_NAME" <<'PYEOF'
import sys, psycopg
with psycopg.connect(sys.argv[1], autocommit=True) as c:
    c.execute(f'DROP DATABASE IF EXISTS "{sys.argv[2]}"')
    c.execute(f'CREATE DATABASE "{sys.argv[2]}"')
PYEOF
export DR_DB_URL="${DB_ADMIN_URL%/*}/$DB_NAME"

cd "$ROOT/domain-rag"
"$PY" -m domain_rag.player migrate --sample

(cd "$ROOT/model-serving" && MS_EMBED_BACKEND="$EMBED_BACKEND" MS_EMBED_MODEL="$EMBED_MODEL" MS_EMBED_DIM="$EMBED_DIM" \
  MS_RERANK_BACKEND="$RERANK_BACKEND" MS_RERANK_DEVICE="$RERANK_DEVICE" \
  MS_EMBED_DEVICE="$EMBED_DEVICE" MS_RERANK_DTYPE="$RERANK_DTYPE" MS_OLLAMA_URL="$OLLAMA_URL" \
  exec "$MS_PY" -m uvicorn app.main:app --host 127.0.0.1 --port $MS_PORT) >"$OUT/model-serving.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$MS_PORT/health" model-serving 300      # リランカーの初回ダウンロードに時間がかかる

export DR_EMBED_DIM="$EMBED_DIM" DR_MODEL_SERVING_URL="http://127.0.0.1:$MS_PORT" DR_OLLAMA_URL="$OLLAMA_URL" DR_LLM_MODEL="$LLM_MODEL"
export DR_PLAYER_URL="" DR_DOMAIN_ANALYSIS_DIR="$DA_DIR"
"$PY" -m uvicorn domain_rag.ingest_app:app --host 127.0.0.1 --port $INGEST_PORT >"$OUT/ingest.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$INGEST_PORT/health" ingest
t0=$(date +%s)
curl -fsS -m 3600 -X POST "http://127.0.0.1:$INGEST_PORT/api/admin/ingest" >"$OUT/ingest-result.json"
ingest_s=$(( $(date +%s) - t0 ))

"$PY" -m uvicorn domain_rag.query_app:app --host 127.0.0.1 --port $QUERY_PORT >"$OUT/query.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$QUERY_PORT/health" query

"$PY" -I - "$OUT" "$LABEL" "$ingest_s" "$EMBED_BACKEND" "$EMBED_MODEL" "$EMBED_DIM" "$RERANK_BACKEND" "$RERANK_DEVICE" "$LLM_MODEL" "$ASK" "$(git -C "$ROOT" rev-parse --short HEAD)" "$EMBED_DEVICE" "$RERANK_DTYPE" "$gpu_before" <<'PYEOF'
import datetime, json, subprocess, sys
out, label, ingest_s, eb, em, ed, rb, rd, llm, ask, commit, edev, rdt, gpu_before = sys.argv[1:]
def sh(*a):
    try:
        return subprocess.run(a, capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return ""
sources = [{k: (len(s[k]) if k == "failed" else s[k]) for k in ("source", "documents", "indexed", "skipped", "failed")}
           for s in json.load(open(f"{out}/ingest-result.json"))["sources"]]
json.dump({"label": label, "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "commit": commit,
           "embed": {"backend": eb, "model": em, "dim": int(ed), "device": edev}, "rerank": {"backend": rb, "device": rd, "dtype": rdt},
           "llm": llm if ask == "1" else None, "ingest_seconds": int(ingest_s), "sources": sources,
           "gpu_used_mib_before": int(gpu_before) if gpu_before.strip().isdigit() else None,
           "gpu": sh("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"), "ollama": sh("ollama", "--version")},
          open(f"{out}/config.json", "w"), ensure_ascii=False, indent=1)
for s in sources:
    print(f"  {s['source']:<16} documents={s['documents']} indexed={s['indexed']} skipped={s['skipped']} failed={s['failed']}")
PYEOF

run_eval() { # 名前 ゴールデンセット ロール
  BASE="http://127.0.0.1:$QUERY_PORT" USER_ROLE="$3" OUT="$OUT/$1.jsonl" ASK="$ASK" \
    "$PY" -I "$ROOT/ops/tools/rag-eval.py" run "$ROOT/ops/rag-eval/$2"
  "$PY" -I "$ROOT/ops/tools/rag-eval.py" report "$OUT/$1.jsonl" | tee "$OUT/$1.report.txt"
}
run_eval gns golden-gns-ja.jsonl CS
if [[ -d "$DA_DIR" ]]; then
  run_eval domain-analysis golden-domain-analysis-ja.jsonl "${DA_ROLE:-CS}"
else
  echo "(設計ドキュメントのフォルダーがない — domain-analysis の評価は飛ばした: $DA_DIR)"
fi
# Ollama に載っているモデル(size_vram = 0 なら CPU だけ)。LLM の大きさは実際と合わないことがある — 層の数は journalctl -u ollama の「offloaded N/M layers」で見る。
curl -fsS -m 10 "$OLLAMA_URL/api/ps" >"$OUT/ollama-ps.json" 2>/dev/null || rm -f "$OUT/ollama-ps.json"
echo "→ $OUT"
