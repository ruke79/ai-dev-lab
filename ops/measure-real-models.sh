#!/usr/bin/env bash
# 実際のモデルで測る — 検索(3 構成の比較) · 回答 · 照会の選択。GPU のあるホストの端末で実行する。
#
#   ops/measure-real-models.sh check    前提の確認だけ(何も起動しない)
#   ops/measure-real-models.sh          全部(検索 → 回答 → 照会の選択)
#
# 何をするか: 使い捨ての PostgreSQL(docker、127.0.0.1 のみ、終わったら消す)に、固定したコミットの domain-analysis と
#   架空のサンプルデータを入れ、構成を変えて同じ質問で測る。普段使っている DB · サービスには触らない。
#   A fake   テスト用の埋め込み(hash) + 単語の重なり(lexical) — これまで README に載せていた数値の構成
#   B embed  bge-m3 + リランクなし
#   C full   bge-m3 + bge-reranker-v2-m3
# 結果: build/measure/<UTC>/ (summary.txt · 質問ごとの jsonl · サービスのログ)
#
# 環境変数: LLM(gemma4:12b) · PHASES("search ask router") · CONFIGS("fake embed full") · ASK_RERANK_DEVICE(cpu — 12GB の VRAM を LLM に空ける)
#   REAL_RERANK(cross-encoder — lexical にするとモデルなしでスクリプト自体を試せる) · ROUTER_REPEAT(1) · OLLAMA(http://localhost:11434) · DB_URL(指定すると docker を使わない。その DB の drag · player スキーマは作り直す)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
LLM=${LLM:-gemma4:12b}
PHASES=${PHASES:-search ask router}
CONFIGS=${CONFIGS:-fake embed full}
OLLAMA=${OLLAMA:-http://localhost:11434}
ASK_RERANK_DEVICE=${ASK_RERANK_DEVICE:-cpu}
DOCS_COMMIT=c150a6209c4592796ae615da068b8abb4a8ef614
DOCS_REPO=https://github.com/ruke79/domain-analysis
MS_PORT=18000 IN_PORT=18101 Q_PORT=18102 PG_PORT=55432
PG_NAME=ai-dev-lab-measure-pg
DR_PY=$ROOT/domain-rag/.venv/bin/python
MS_PY=$ROOT/model-serving/.venv/bin/python
GOLDEN="domain-analysis gns paraphrase"

die() { echo "⛔ $*" >&2; exit 1; }
has() { [[ " $1 " == *" $2 "* ]]; }

check() {
  local bad=0
  say() { echo "$1 $2"; [[ $1 == ⛔ ]] && bad=1; return 0; }
  "$DR_PY" -c 'import fastapi, psycopg_pool, uvicorn' 2>/dev/null && say ✅ "domain-rag の仮想環境" || say ⛔ "domain-rag/.venv がない — python3 -m venv domain-rag/.venv && domain-rag/.venv/bin/pip install -r domain-rag/requirements.txt"
  "$MS_PY" -c 'import fastapi, uvicorn' 2>/dev/null && say ✅ "model-serving の仮想環境" || say ⛔ "model-serving/.venv がない — requirements-gpu.txt の手順で作る"
  if [[ ${REAL_RERANK:-cross-encoder} == cross-encoder ]] && { has "$CONFIGS" full || has "$PHASES" ask; }; then
    "$MS_PY" -c 'import sentence_transformers' 2>/dev/null && say ✅ "sentence-transformers(リランク)" || say ⛔ "sentence-transformers がない — model-serving/requirements-gpu.txt"
  fi
  local tags; tags=$(curl -fsS -m 5 "$OLLAMA/api/tags" 2>/dev/null) || tags=""
  if [[ -z $tags ]]; then say ⛔ "Ollama に届かない($OLLAMA)"; else
    local m; for m in bge-m3 "$LLM"; do
      python3 -I -c 'import json,sys; w=sys.argv[1]; n=[x["name"] for x in json.load(sys.stdin)["models"]]; sys.exit(0 if w in n or w+":latest" in n else 1)' "$m" <<<"$tags" \
        && say ✅ "Ollama のモデル $m" || say ⛔ "Ollama にモデル $m がない — ollama pull $m"
    done
  fi
  if [[ -z ${DB_URL:-} ]]; then docker info >/dev/null 2>&1 && say ✅ docker || say ⛔ "docker を使えない(権限か、起動していない)"; fi
  if command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
    say ✅ "GPU $(nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader | head -1)"
  else say ⚠️  "GPU が見えない — CPU で動くので時間がかかり、遅延の数値は使えない"; fi
  local free; free=$(awk '/MemAvailable/ {print int($2/1024/1024)}' /proc/meminfo)
  (( free >= 8 )) && say ✅ "空きメモリ ${free}GB" || say ⚠️  "空きメモリ ${free}GB — 8GB 以上を勧める(ほかの VM を止める)"
  local p; for p in $MS_PORT $IN_PORT $Q_PORT; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$p") 2>/dev/null; then say ⛔ "ポート $p が使用中"; fi
  done
  return $bad
}

PIDS=()
stop_services() { local p; for p in "${PIDS[@]:-}"; do [[ -n $p ]] && kill "$p" 2>/dev/null || true; done; for p in "${PIDS[@]:-}"; do [[ -n $p ]] && wait "$p" 2>/dev/null || true; done; PIDS=(); }
cleanup() { stop_services; [[ -n ${PG_STARTED:-} ]] && docker rm -f "$PG_NAME" >/dev/null 2>&1 || true; }

wait_up() { # url 秒 ログ
  local i; for ((i = 0; i < $2; i++)); do
    curl -fsS -m 2 "$1" >/dev/null 2>&1 && return 0
    kill -0 "${PIDS[-1]}" 2>/dev/null || { tail -20 "$3" >&2; die "サービスが落ちた — $3"; }
    sleep 1
  done
  tail -20 "$3" >&2; die "起動しない — $3"
}

serve() { # 構成名 [リランクのデバイス]
  local name=$1 device=${2:-auto} embed rerank
  case $name in
    fake)  embed=hash rerank=lexical ;;
    embed) embed=ollama rerank=none ;;
    full)  embed=ollama rerank=${REAL_RERANK:-cross-encoder} ;;
    *) die "不明な構成 $name" ;;
  esac
  stop_services
  ( cd model-serving && MS_EMBED_BACKEND=$embed MS_RERANK_BACKEND=$rerank MS_RERANK_DEVICE=$device MS_OLLAMA_URL=$OLLAMA MS_REQUEST_TIMEOUT_S=120 \
      exec "$MS_PY" -m uvicorn app.main:app --host 127.0.0.1 --port $MS_PORT ) >"$OUT/$name-model-serving.log" 2>&1 & PIDS+=($!)
  wait_up "http://127.0.0.1:$MS_PORT/health" 300 "$OUT/$name-model-serving.log"
  export DR_DB_URL=$DB_URL DR_DOMAIN_ANALYSIS_DIR=$DOCS DR_MODEL_SERVING_URL=http://127.0.0.1:$MS_PORT DR_OLLAMA_URL=$OLLAMA DR_LLM_MODEL=$LLM DR_PLAYER_URL=
  ( cd domain-rag && exec "$DR_PY" -m uvicorn domain_rag.ingest_app:app --host 127.0.0.1 --port $IN_PORT ) >"$OUT/$name-ingest.log" 2>&1 & PIDS+=($!)
  wait_up "http://127.0.0.1:$IN_PORT/health" 60 "$OUT/$name-ingest.log"
  curl -fsS -m 1800 -X POST "http://127.0.0.1:$IN_PORT/api/admin/ingest" >"$OUT/$name-ingest.json"
  curl -fsS "http://127.0.0.1:$IN_PORT/api/admin/index/stats" >"$OUT/$name-index.json"
  ( cd domain-rag && exec "$DR_PY" -m uvicorn domain_rag.query_app:app --host 127.0.0.1 --port $Q_PORT ) >"$OUT/$name-query.log" 2>&1 & PIDS+=($!)
  wait_up "http://127.0.0.1:$Q_PORT/health" 60 "$OUT/$name-query.log"
}

evaluate() { # 接頭辞 ASK
  local g; for g in $GOLDEN; do
    echo "── $1 / $g"
    BASE=http://127.0.0.1:$Q_PORT ASK=$2 OUT=$OUT/$1-$g.jsonl python3 -I ops/tools/rag-eval.py run "ops/rag-eval/golden-$g-ja.jsonl" >"$OUT/$1-$g.txt" 2>&1 \
      || { tail -5 "$OUT/$1-$g.txt" >&2; die "評価に失敗 — $OUT/$1-$g.txt"; }
  done
}

summary() {
  python3 -I - "$OUT" "$ROOT" <<'PY'
import importlib.util, json, pathlib, sys
out, root = pathlib.Path(sys.argv[1]), sys.argv[2]
spec = importlib.util.spec_from_file_location("rag_eval", f"{root}/ops/tools/rag-eval.py"); ev = importlib.util.module_from_spec(spec); spec.loader.exec_module(ev)
sets = ["domain-analysis", "gns", "paraphrase"]
print("## 検索(A fake = テスト用 · B embed = bge-m3 · C full = bge-m3 + リランク)")
print(f"{'質問セット':<18}{'構成':<8}{'top1':>7}{'top3':>7}{'hit@10':>8}{'MRR':>7}{'p50ms':>7}{'縮退':>5}")
for g in sets:
    for c in ("fake", "embed", "full"):
        p = out / f"{c}-{g}.jsonl"
        if p.exists():
            meta, rs = ev.read_run(str(p)); s = ev.summarize(rs, 10)
            print(f"{g:<18}{c:<8}{s['top1']:>7.3f}{s['top3']:>7.3f}{s['hit@10']:>8.3f}{s['mrr@10']:>7.3f}{s['search_p50_ms']:>7}{s['degraded']:>5}")
print("\n## 回答(構成 C)")
for g in sets:
    p = out / f"ask-{g}.jsonl"
    if p.exists():
        _, rs = ev.read_run(str(p)); s = ev.summarize(rs, 10)
        print(g, json.dumps({k: s.get(k) for k in ("answer_must_ok", "answer_refusal_rate", "unanswerable_refused", "citation_precision", "llm_p50_ms", "llm_p95_ms", "ask_degraded")}, ensure_ascii=False))
r = out / "router.txt"
if r.exists():
    t = r.read_text(encoding="utf-8"); print("\n## 照会の選択\n" + t[t.index("\n{") + 1:] if "\n{" in t else t)
PY
}

[[ ${1:-} == check ]] && { check; exit; }
[[ -z ${1:-} ]] || die "使い方: $0 [check]"
check || die "前提が足りない(上の ⛔)"

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT=$ROOT/build/measure/$STAMP
mkdir -p "$OUT"
trap cleanup EXIT
trap 'exit 130' INT TERM

DOCS=$ROOT/build/measure/domain-analysis
[[ -d $DOCS/.git ]] || git clone -q "$DOCS_REPO" "$DOCS"
git -C "$DOCS" checkout -q "$DOCS_COMMIT"

if [[ -z ${DB_URL:-} ]]; then
  docker container inspect "$PG_NAME" >/dev/null 2>&1 && die "コンテナ $PG_NAME が残っている — 前の実行が動いていないか確かめて docker rm -f $PG_NAME"
  docker run -d --name "$PG_NAME" --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD=measure -e POSTGRES_DB=rag -p "127.0.0.1:$PG_PORT:5432" pgvector/pgvector:pg17 >/dev/null
  PG_STARTED=1
  DB_URL=postgresql://postgres:measure@127.0.0.1:$PG_PORT/rag
fi
for _ in $(seq 60); do "$DR_PY" -c 'import psycopg,sys; psycopg.connect(sys.argv[1], connect_timeout=2).close()' "$DB_URL" 2>/dev/null && break; sleep 1; done
"$DR_PY" -c 'import psycopg,sys
with psycopg.connect(sys.argv[1], autocommit=True) as c: c.execute("DROP SCHEMA IF EXISTS drag CASCADE"); c.execute("DROP SCHEMA IF EXISTS player CASCADE")' "$DB_URL"
( cd domain-rag && DR_DB_URL=$DB_URL "$DR_PY" -m domain_rag.player migrate --sample )

{ echo "commit $(git rev-parse --short HEAD) · docs $DOCS_COMMIT · LLM $LLM · 開始 $STAMP"
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null || echo "GPU なし"
  curl -fsS "$OLLAMA/api/tags" | python3 -I -c 'import json,sys
for m in json.load(sys.stdin)["models"]: print("ollama", m["name"], m.get("digest","")[:12], m.get("details",{}).get("quantization_level",""))'; } >"$OUT/env.txt"

if has "$PHASES" search; then
  for c in $CONFIGS; do echo "▶ 検索 $c"; serve "$c"; evaluate "$c" 0; done
fi
if has "$PHASES" ask; then
  echo "▶ 回答(LLM $LLM)"; serve full "$ASK_RERANK_DEVICE"; evaluate ask 1
fi
stop_services
if has "$PHASES" router; then
  echo "▶ 照会の選択"
  DR_OLLAMA_URL=$OLLAMA DR_LLM_MODEL=$LLM OUT=$OUT/router.jsonl REPEAT=${ROUTER_REPEAT:-1} "$DR_PY" ops/tools/router-eval.py >"$OUT/router.txt" 2>&1 || echo "⚠️  照会の選択にエラーがある — $OUT/router.txt"
fi
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader >>"$OUT/env.txt" 2>/dev/null || true
{ cat "$OUT/env.txt"; echo; summary; } | tee "$OUT/summary.txt"
echo "→ $OUT"
