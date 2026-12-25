#!/usr/bin/env bash
# 検索評価のスモーク — テスト用バックエンド(hash 埋め込み · lexical リランク)でサービスを起動し、
# サンプルデータをインデックスして ops/rag-eval/golden-gns-ja.jsonl を評価し、基準値と比べる(gate)。
# CI(.github/workflows/ci.yml)とローカルの両方で同じものを実行する。
#
#   ops/ci/eval-smoke.sh            評価して基準値(ops/rag-eval/baseline-ci-gns.json)と比べる
#   UPDATE_BASELINE=1 ops/ci/eval-smoke.sh   基準値を今回の結果で書き換える(検索を意図して変えたとき)
#
# 環境変数: SMOKE_RERANK_BACKEND(lexical — none にするとリランクなし。ゲートが劣化を止めることの確認用) ·
#           DR_DB_URL(空のデータベース — drag · player スキーマを作る。pytest が使ったデータベースとは分ける) · PYTHON(python3) · OUT_DIR(build/rag-eval)
# 注意: ここで測るのは「検索の配線が壊れていないか」であり、実際のモデルの品質ではない(hash 埋め込みは意味を理解しない)。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-python3}"
export DR_DB_URL="${DR_DB_URL:-postgresql://postgres:postgres@127.0.0.1:5432/rag}"
OUT_DIR="${OUT_DIR:-$ROOT/build/rag-eval}"
BASELINE="$ROOT/ops/rag-eval/baseline-ci-gns.json"
DIM=256
MS_PORT=18000; INGEST_PORT=18101; QUERY_PORT=18102
mkdir -p "$OUT_DIR"
pids=()
cleanup() { for p in "${pids[@]:-}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

wait_http() { # URL 名前
  for _ in $(seq 1 60); do curl -fsS -o /dev/null "$1" 2>/dev/null && return 0; sleep 0.5; done
  echo "⛔ $2 が起動しない: $1" >&2; tail -n 30 "$OUT_DIR/$2.log" >&2 || true; exit 1
}

cd "$ROOT/domain-rag"
"$PY" -m domain_rag.player migrate --sample

(cd "$ROOT/model-serving" && MS_EMBED_BACKEND=hash MS_RERANK_BACKEND="${SMOKE_RERANK_BACKEND:-lexical}" MS_EMBED_DIM=$DIM \
  exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port $MS_PORT) >"$OUT_DIR/model-serving.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$MS_PORT/health" model-serving

export DR_EMBED_DIM=$DIM DR_MODEL_SERVING_URL="http://127.0.0.1:$MS_PORT"
# 定型照会 · LLM は使わない(検索だけを測る)。設計ドキュメントのソースはフォルダーがないのでスキップされる。
export DR_PLAYER_URL="" DR_DOMAIN_ANALYSIS_DIR="${DR_DOMAIN_ANALYSIS_DIR:-$OUT_DIR/no-domain-analysis}"
"$PY" -m uvicorn domain_rag.ingest_app:app --host 127.0.0.1 --port $INGEST_PORT >"$OUT_DIR/ingest.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$INGEST_PORT/health" ingest
curl -fsS -X POST "http://127.0.0.1:$INGEST_PORT/api/admin/ingest" >"$OUT_DIR/ingest-result.json"
# 設計ドキュメント以外のソースで 1 件でも失敗していたら止める — 空のインデックスを評価して「0 点の基準値」を作らないため。
"$PY" -I - "$OUT_DIR/ingest-result.json" <<'PYEOF'
import json, sys
bad = False
for s in json.load(open(sys.argv[1]))["sources"]:
    print(f"  {s['source']:<16} documents={s['documents']} indexed={s['indexed']} skipped={s['skipped']} failed={len(s['failed'])}")
    if s["source"] != "domain-analysis" and (s["failed"] or s["documents"] == 0):
        bad = True
if bad:
    sys.exit("⛔ インデックス作成に失敗したドキュメントがある — ingest.log を見る"
             "(別の次元で作られた drag スキーマが残っているなら、空のデータベースを DR_DB_URL に指定する)")
PYEOF

"$PY" -m uvicorn domain_rag.query_app:app --host 127.0.0.1 --port $QUERY_PORT >"$OUT_DIR/query.log" 2>&1 &
pids+=($!)
wait_http "http://127.0.0.1:$QUERY_PORT/health" query

RUN="$OUT_DIR/ci-gns.jsonl"
BASE="http://127.0.0.1:$QUERY_PORT" USER_ROLE=CS OUT="$RUN" \
  "$PY" -I "$ROOT/ops/tools/rag-eval.py" run "$ROOT/ops/rag-eval/golden-gns-ja.jsonl"

if [[ "${UPDATE_BASELINE:-0}" == "1" ]]; then
  "$PY" -I "$ROOT/ops/tools/rag-eval.py" baseline "$RUN" "$BASELINE"
else
  "$PY" -I "$ROOT/ops/tools/rag-eval.py" gate "$RUN" "$BASELINE"
fi
